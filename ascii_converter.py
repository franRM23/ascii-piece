#!/usr/bin/env python3
"""
Conversor ultrarrápido de imágenes y vídeos a arte ASCII usando `image2ascii`.

Características:
  - Motor vectorizado con NumPy basado en las formas, paleta y configuración de `image2ascii`
    (hasta ~100x más rápido que el bucle por celdas original).
  - Adaptación automática al tamaño actual de la terminal (ancho y alto, sin desbordamientos).
  - Soporta imágenes (terminal, .txt, .html) y vídeos (reproducción fluida en terminal o .txt).
"""

import argparse
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Optional, Tuple

import colorama

if os.name == "nt":
    import msvcrt
else:
    msvcrt = None

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff", ".tif", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".wmv", ".m4v"}
DEFAULT_FRAMES_DIR = Path(__file__).resolve().parent / "frames_ascii"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _get_live_terminal_size() -> Tuple[int, int]:
    """
    Obtiene el tamaño real en vivo de la ventana de terminal (cols, líneas).
    Prioriza `os.get_terminal_size()` para leer la consola real de Windows sin depender
    de variables de entorno `COLUMNS`/`LINES` obsoletas.
    """
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            sz = os.get_terminal_size(stream.fileno())
            if sz.columns > 0 and sz.lines > 0:
                return sz.columns, sz.lines
        except (OSError, ValueError, AttributeError):
            continue
    sz = shutil.get_terminal_size(fallback=(120, 40))
    return sz.columns, sz.lines


@lru_cache(maxsize=64)
def _sample_indices(src_len: int, dst_len: int) -> Tuple[int, ...]:
    """Calcula índices de muestreo uniforme para reescalar filas o columnas ASCII."""
    if dst_len <= 1 or src_len <= 1:
        return (0,) * max(1, dst_len)
    return tuple(int(i * (src_len - 1) / (dst_len - 1)) for i in range(dst_len))


def _resize_ascii_frame(
    frame_text: str,
    *,
    target_width: Optional[int] = None,
    scale: Optional[float] = None,
    fit_terminal: bool = True,
) -> Tuple[str, int, int]:
    """
    Reescala un fotograma ASCII ya generado al vuelo (sin reconvertir el vídeo).
    Devuelve `(texto_reescalado, ancho_final, alto_final)`.
    """
    lines = frame_text.splitlines()
    if not lines:
        return frame_text, 0, 0

    has_ansi = "\x1b[" in frame_text
    src_h = len(lines)
    first_plain = _ANSI_RE.sub("", lines[0]) if has_ansi else lines[0]
    src_w = len(first_plain)
    if src_w == 0:
        return frame_text, 0, src_h

    # Calcular resolución destino manteniendo proporción
    if target_width is not None and target_width > 0:
        dst_w = max(1, target_width)
        dst_h = max(1, round(src_h * (dst_w / src_w)))
        if fit_terminal:
            term_cols, term_lines = _get_live_terminal_size()
            max_w = max(1, term_cols - 1)
            max_h = max(1, term_lines - 2)
            if dst_w > max_w or dst_h > max_h:
                factor = min(max_w / dst_w, max_h / dst_h)
                dst_w = max(1, int(dst_w * factor))
                dst_h = max(1, int(dst_h * factor))
    elif fit_terminal:
        term_cols, term_lines = _get_live_terminal_size()
        max_w = max(1, term_cols - 1)
        max_h = max(1, term_lines - 2)  # deja 1 línea para barra de estado
        # Ajusta primero al tamaño de la terminal y luego aplica `scale` (ej. 0.5 = mitad de resolución)
        res_scale = float(scale) if (scale is not None and scale > 0) else 1.0
        factor = min(max_w / src_w, max_h / src_h) * min(res_scale, 1.0)
        dst_w = max(1, int(src_w * factor))
        dst_h = max(1, int(src_h * factor))
    elif scale is not None and scale > 0:
        dst_w = max(1, round(src_w * scale))
        dst_h = max(1, round(src_h * scale))
    else:
        dst_w, dst_h = src_w, src_h

    if dst_w == src_w and dst_h == src_h:
        return frame_text, src_w, src_h

    row_idx = _sample_indices(src_h, dst_h)
    col_idx = _sample_indices(src_w, dst_w)

    if not has_ansi:
        out_lines = []
        for r in row_idx:
            row = lines[r]
            r_len = len(row)
            if r_len >= src_w:
                out_lines.append("".join(row[c] for c in col_idx))
            else:
                out_lines.append("".join(row[c] if c < r_len else " " for c in col_idx))
        return "\n".join(out_lines), dst_w, dst_h

    # Reescalado preservando códigos ANSI
    out_lines = []
    for r in row_idx:
        row = lines[r]
        cells = []
        active_ansi = ""
        pos = 0
        for m in _ANSI_RE.finditer(row):
            if m.start() > pos:
                for ch in row[pos : m.start()]:
                    cells.append((active_ansi, ch))
            active_ansi = m.group(0)
            pos = m.end()
        if pos < len(row):
            for ch in row[pos:]:
                cells.append((active_ansi, ch))

        c_len = len(cells)
        parts = []
        last_ansi = ""
        for c in col_idx:
            ansi_code, ch = cells[c] if c < c_len else ("", " ")
            if ansi_code != last_ansi:
                parts.append(ansi_code)
                last_ansi = ansi_code
            parts.append(ch)
        out_lines.append("".join(parts))

    return "\n".join(out_lines), dst_w, dst_h


def _poll_key() -> Optional[str]:
    """Lee una tecla sin bloquear en Windows (para controlar velocidad/pausa en vivo)."""
    if msvcrt is None or not msvcrt.kbhit():
        return None
    try:
        ch = msvcrt.getwch()
        # Ignorar prefijos de teclas especiales
        if ch in ("\x00", "\xe0") and msvcrt.kbhit():
            msvcrt.getwch()
            return None
        return ch
    except OSError:
        return None


def play_ascii_frames(
    frames_dir: Path,
    *,
    target_fps: Optional[float] = None,
    speed: float = 1.0,
    width: Optional[int] = None,
    scale: Optional[float] = None,
    fit_terminal: bool = True,
    loop: bool = False,
) -> None:
    """
    Reproduce en la terminal una secuencia de fotogramas ASCII guardados en `frames_dir`.
    Soporta ajuste de velocidad (`--speed`, `--fps` y teclas `+`/`-`/`0`/`Espacio`)
    y ajuste de resolución al vuelo (`-w`, `--scale` y adaptación automática a la terminal).
    """
    if not frames_dir.is_dir():
        raise FileNotFoundError(f"No existe la carpeta de fotogramas: '{frames_dir}'.")

    meta_fps = 24.0
    frame_count = 0
    meta_path = frames_dir / "metadata.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta_fps = float(meta.get("fps", 24.0)) or 24.0
            frame_count = int(meta.get("frame_count", 0))
        except (ValueError, OSError):
            pass

    if frame_count > 0 and (frames_dir / "frame_00001.txt").is_file():
        frame_paths = [frames_dir / f"frame_{i:05d}.txt" for i in range(1, frame_count + 1)]
    else:
        frame_paths = sorted(frames_dir.glob("frame_*.txt"))
        if not frame_paths:
            raise FileNotFoundError(f"No se encontraron archivos 'frame_*.txt' en '{frames_dir}'.")

    total_frames = len(frame_paths)
    base_fps = target_fps if (target_fps is not None and target_fps > 0) else meta_fps
    cur_speed = max(0.05, float(speed))
    cur_scale = float(scale) if (scale is not None and scale > 0) else 1.0
    cur_width = width
    paused = False

    # Cola de precarga en segundo plano (64 fotogramas por delante) -> arranque instantáneo
    prefetch_q: "queue.Queue[Optional[Tuple[int, str]]]" = queue.Queue(maxsize=64)
    stop_event = threading.Event()

    def _loader() -> None:
        try:
            while not stop_event.is_set():
                for idx, path in enumerate(frame_paths, start=1):
                    if stop_event.is_set():
                        return
                    try:
                        text = path.read_text(encoding="utf-8")
                    except OSError:
                        continue
                    while not stop_event.is_set():
                        try:
                            prefetch_q.put((idx, text), timeout=0.1)
                            break
                        except queue.Full:
                            continue
                if not loop:
                    break
        finally:
            try:
                prefetch_q.put(None, timeout=0.5)
            except queue.Full:
                pass

    loader_thread = threading.Thread(target=_loader, daemon=True)
    loader_thread.start()

    try:
        sys.stdout.write("\x1b[?25l\x1b[2J\x1b[H")
        sys.stdout.flush()

        next_tick = time.monotonic()
        last_dims: Optional[Tuple[int, int]] = None

        while True:
            # Procesar teclas de control en vivo
            key = _poll_key()
            while key is not None:
                if key in ("q", "Q", "\x1b"):
                    return
                elif key == " ":
                    paused = not paused
                    next_tick = time.monotonic()
                elif key in ("+", "=", "]"):
                    cur_speed = min(16.0, cur_speed * 1.25)
                elif key in ("-", "_", "["):
                    cur_speed = max(0.05, cur_speed * 0.8)
                elif key == "0":
                    cur_speed = 1.0
                elif key in (",", "<", "z", "Z"):
                    cur_width = None
                    cur_scale = max(0.1, round(cur_scale - 0.1, 2))
                elif key in (".", ">", "x", "X"):
                    cur_width = None
                    cur_scale = min(1.0, round(cur_scale + 0.1, 2))
                elif key in ("r", "R"):
                    cur_width = None
                    cur_scale = 1.0
                key = _poll_key()

            if paused:
                time.sleep(0.05)
                continue

            item = prefetch_q.get()
            if item is None:
                break

            frame_num, raw_text = item
            rendered, out_w, out_h = _resize_ascii_frame(
                raw_text,
                target_width=cur_width,
                scale=cur_scale,
                fit_terminal=fit_terminal,
            )

            eff_fps = base_fps * cur_speed
            frame_delay = 1.0 / max(0.1, eff_fps)

            cur_dims = (out_w, out_h)
            prefix = "\x1b[2J\x1b[H" if (last_dims is not None and cur_dims != last_dims) else "\x1b[H"
            last_dims = cur_dims

            status = (
                f"\x1b[0m\n"
                f"Frame {frame_num}/{total_frames} | {eff_fps:.1f} FPS ({cur_speed:.2f}x) | "
                f"{out_w}x{out_h} ({int(cur_scale * 100)}%) | [+/-] vel  [z/x] res  [Espacio] pausa  [q] salir\x1b[K"
            )
            sys.stdout.write(prefix + rendered + status)
            sys.stdout.flush()

            next_tick += frame_delay
            now = time.monotonic()
            sleep_time = next_tick - now
            if sleep_time > 0:
                time.sleep(sleep_time)
            elif sleep_time < -frame_delay * 3:
                next_tick = now
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        sys.stdout.write("\x1b[0m\x1b[?25h\n")
        sys.stdout.flush()


# Salida rápida para `--play`: evita importar cv2, numpy, PIL y matplotlib al solo reproducir
def _maybe_fast_play() -> Optional[int]:
    if "--play" not in sys.argv[1:]:
        return None
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--play", nargs="?", const=DEFAULT_FRAMES_DIR, default=None, type=Path)
    parser.add_argument("--fps", type=float, default=None)
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("-w", "--width", type=int, default=None)
    parser.add_argument("--scale", type=float, default=None)
    parser.add_argument("--fit-height", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--loop", action="store_true")
    known, _ = parser.parse_known_args()
    if known.play is None:
        return None

    colorama.init(autoreset=True)
    if os.name == "nt":
        os.system("")
    try:
        play_ascii_frames(
            known.play,
            target_fps=known.fps,
            speed=known.speed,
            width=known.width,
            scale=known.scale,
            fit_terminal=known.fit_height,
            loop=known.loop,
        )
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__" and "--play" in sys.argv[1:] and "-h" not in sys.argv[1:] and "--help" not in sys.argv[1:]:
    _rc = _maybe_fast_play()
    if _rc is not None:
        raise SystemExit(_rc)

import cv2
import numpy as np
from PIL import Image

from image2ascii.color import ANSIColorConverter
from image2ascii.config import Config
from image2ascii.core import EMPTY_CHARACTER, Image2ASCII
from image2ascii.geometry import EmptyShape, FilledShape, PolygonShape
from image2ascii.output import ANSIFormatter, HTMLFormatter

# Paleta ANSI de 16 colores de image2ascii precalculada
_ANSI_CONVERTER = ANSIColorConverter()
_ANSI_PALETTE_RGB = np.array(
    [c.source.array for c in _ANSI_CONVERTER.colors], dtype=np.int32
)  # (16, 3)
_ANSI_CODES = tuple(c.ansi for c in _ANSI_CONVERTER.colors)


@lru_cache(maxsize=64)
def _get_shape_masks(section_width: int, section_height: int) -> Tuple[np.ndarray, np.ndarray, int]:
    """
    Precalcula y cachea las máscaras booleanas (en {-1, +1}) de las 10 formas de `image2ascii`
    para un tamaño de celda dado. Permite evaluar todas las celdas de golpe con un producto matricial.
    """
    dummy = Image2ASCII()
    dummy.init_shapes(section_width, section_height)

    chars = np.array([s.char for s in dummy.shapes])
    box_size = section_width * section_height
    masks = np.empty((len(dummy.shapes), box_size), dtype=np.float32)

    # Coordenadas 1-indexadas (x, y) en orden row-major (y, x)
    yy, xx = np.mgrid[1 : section_height + 1, 1 : section_width + 1]
    grid_points = np.column_stack((xx.ravel(), yy.ravel()))

    for idx, shape in enumerate(dummy.shapes):
        if isinstance(shape, EmptyShape):
            mask_bool = np.zeros(box_size, dtype=bool)
        elif isinstance(shape, FilledShape):
            mask_bool = np.ones(box_size, dtype=bool)
        elif isinstance(shape, PolygonShape):
            mask_bool = np.asarray(shape.path.contains_points(grid_points), dtype=bool)
        else:
            mask_bool = np.zeros(box_size, dtype=bool)

        # Codificación en {-1.0, +1.0}: conforming_points = (N + v · m) / 2
        masks[idx] = np.where(mask_bool, 1.0, -1.0)

    return chars, masks.T, box_size


def _fast_rgba_and_visibility(image: Image.Image, config: Config) -> Tuple[np.ndarray, np.ndarray]:
    """Convierte PIL.Image RGBA a arrays NumPy (RGB uint8 y visibilidad bool) sin copias innecesarias."""
    rgba = np.asarray(image, dtype=np.uint8)
    rgb = rgba[:, :, :3]
    alpha_ok = rgba[:, :, 3] >= 0x80

    if config.fill_all:
        vis = alpha_ok
    else:
        # Brillo percibido idéntico al de image2ascii.core.get_matrix
        brightness = (
            rgb[:, :, 0].astype(np.float32) * 0.299
            + rgb[:, :, 1].astype(np.float32) * 0.587
            + rgb[:, :, 2].astype(np.float32) * 0.114
        )
        if not config.invert:
            vis = alpha_ok & (brightness >= 128.0)
        else:
            vis = alpha_ok & (brightness < 128.0)

    return rgb, vis


def _compute_terminal_width(
    img_w: int,
    img_h: int,
    ratio: float,
    *,
    fit_height: bool = True,
) -> int:
    """Calcula el ancho en caracteres óptimo para encajar en la terminal actual."""
    term_cols, term_lines = _get_live_terminal_size()
    max_w = max(1, term_cols - 1)

    if fit_height and img_h > 0 and img_w > 0:
        max_h = max(1, term_lines - 2)
        # out_height ≈ out_width * (img_h / img_w) / ratio
        max_w_by_height = int(max_h * ratio * (img_w / img_h))
        return max(1, min(max_w, max_w_by_height))

    return max_w


def _resolve_target_width(
    img_w: int,
    img_h: int,
    *,
    width: Optional[int],
    pixels_per_char: Optional[float],
    ratio: float,
    to_file: bool,
    fit_height: bool,
    scale: Optional[float] = None,
) -> int:
    """Determina el ancho en caracteres según las opciones del usuario o el tamaño de la terminal."""
    if width is not None:
        base_w = max(1, width)
    elif pixels_per_char is not None:
        base_w = max(1, round(img_w / max(0.1, pixels_per_char)))
    elif not to_file:
        base_w = _compute_terminal_width(img_w, img_h, ratio, fit_height=fit_height)
    else:
        base_w = max(1, min(img_w, 240))

    if scale is not None and scale > 0:
        return max(1, round(base_w * scale))
    return base_w


def _fast_crop_if_needed(image: Image.Image, config: Config) -> Image.Image:
    """Recorta bordes vacíos de forma vectorizada si `config.crop` está activado."""
    if not config.crop:
        return image
    _, vis = _fast_rgba_and_visibility(image, config)
    ys, xs = np.nonzero(vis)
    if ys.size == 0:
        return image
    left, right = int(xs.min()), int(xs.max()) + 1
    upper, lower = int(ys.min()), int(ys.max()) + 1
    if left == 0 and upper == 0 and right == image.width and lower == image.height:
        return image
    return image.crop((left, upper, right, lower))


def _closest_ansi_indices(cell_rgb: np.ndarray) -> np.ndarray:
    """Calcula el índice del color ANSI más cercano (0..15) para todas las celdas en paralelo."""
    rgb = cell_rgb.astype(np.int32)  # (N, 3)
    r = rgb[:, 0:1]
    g = rgb[:, 1:2]
    b = rgb[:, 2:3]

    pr = _ANSI_PALETTE_RGB[:, 0][None, :]
    pg = _ANSI_PALETTE_RGB[:, 1][None, :]
    pb = _ANSI_PALETTE_RGB[:, 2][None, :]

    rmean = (pr + r) >> 1
    dr = pr - r
    dg = pg - g
    db = pb - b

    dist_sq = (
        (((512 + rmean) * (dr * dr)) >> 8)
        + 4 * (dg * dg)
        + (((767 - rmean) * (db * db)) >> 8)
    )
    return np.argmin(dist_sq, axis=1)


def preprocess_image(
    image: Image.Image,
    *,
    edge_mode: str = "blend",
    edge_sensitivity: float = 0.5,
    edge_low: Optional[int] = None,
    edge_high: Optional[int] = None,
    clahe_clip: float = 2.0,
    blur_ksize: int = 3,
    edge_strength: float = 0.75,
    negative: bool = False,
) -> Image.Image:
    """
    Pipeline de preprocesamiento con OpenCV antes de la conversión a ASCII:
      1. Conversión a blanco y negro (escala de grises).
      2. Mejora de contraste local (CLAHE), suavizado Gaussiano y enfoque (unsharp mask).
      3. Detección de bordes con Canny (controlada por `edge_sensitivity` de 0.0 a 1.0, o umbrales manuales).
      4. Composición en blanco y negro según `edge_mode` ('blend', 'only' u 'off').
    """
    rgba = np.asarray(image, dtype=np.uint8)
    alpha = rgba[:, :, 3]

    # 1. Conversión a blanco y negro
    gray = cv2.cvtColor(rgba[:, :, :3], cv2.COLOR_RGB2GRAY)

    # 2. Procesamiento de imagen: CLAHE + suavizado + enfoque
    if clahe_clip > 0:
        clahe = cv2.createCLAHE(clipLimit=clahe_clip, tileGridSize=(8, 8))
        enhanced = clahe.apply(gray)
    else:
        enhanced = gray

    k = max(1, int(blur_ksize))
    if k % 2 == 0:
        k += 1
    blurred = cv2.GaussianBlur(enhanced, (k, k), 0) if k > 1 else enhanced
    sharpened = cv2.addWeighted(enhanced, 1.35, blurred, -0.35, 0)

    # 3. Detección de bordes (Canny)
    edges = None
    if edge_mode != "off":
        median = float(np.median(blurred))
        sens = float(np.clip(edge_sensitivity, 0.0, 1.0))
        # sens=0.0 -> scale=1.8 (solo bordes fuertes); sens=0.5 -> scale=1.0; sens=1.0 -> scale=0.2 (máximo detalle)
        scale = 1.8 - 1.6 * sens
        low = edge_low if edge_low is not None else int(np.clip(0.66 * median * scale, 5, 240))
        high = edge_high if edge_high is not None else int(np.clip(max(low + 15, 1.33 * median * scale), 20, 255))
        edges = cv2.Canny(blurred, low, high)

        # Dilatación ligera en imágenes grandes para que los bordes sobrevivan al escalado ASCII
        if max(gray.shape[:2]) >= 400:
            kernel = np.ones((2, 2), dtype=np.uint8)
            edges = cv2.dilate(edges, kernel, iterations=1)

    # 4. Composición final en blanco y negro
    base = (255 - sharpened) if negative else sharpened
    if edge_mode == "only" and edges is not None:
        final_gray = edges
    elif edge_mode == "blend" and edges is not None:
        strength = float(np.clip(edge_strength, 0.0, 1.0))
        final_gray = np.clip(
            base.astype(np.float32) * (1.0 - strength * 0.35) + edges.astype(np.float32) * strength,
            0,
            255,
        ).astype(np.uint8)
    else:
        final_gray = base

    out_rgba = np.dstack((final_gray, final_gray, final_gray, alpha))
    return Image.fromarray(out_rgba, mode="RGBA")


def fast_render(
    converter: Image2ASCII,
    *,
    verbose: bool = False,
    preprocess: bool = True,
    edge_mode: str = "blend",
    edge_sensitivity: float = 0.5,
    edge_low: Optional[int] = None,
    edge_high: Optional[int] = None,
    clahe_clip: float = 2.0,
    blur_ksize: int = 3,
    edge_strength: float = 0.75,
) -> str:
    """
    Renderizado vectorizado compatible con `image2ascii.Image2ASCII`.
    Incluye preprocesamiento en B/N y detección de bordes antes de la conversión.
    """
    if converter.image is None:
        raise ValueError("No hay imagen cargada en el conversor.")

    t0 = time.monotonic()
    config = converter.config
    is_html = issubclass(config.formatter_class, HTMLFormatter)

    if verbose:
        step_msg = (
            f"[1/3] Procesando imagen (B/N + CLAHE + bordes={edge_mode}, sensibilidad={edge_sensitivity:.2f})...\n"
            if preprocess
            else "[1/3] Preparando imagen...\n"
        )
        sys.stderr.write(step_msg)
        sys.stderr.flush()

    image = converter.image
    if config.contrast != 1.0 or config.brightness != 1.0 or config.color_balance != 1.0:
        image = converter.do_enhance(image)

    if preprocess:
        image = preprocess_image(
            image,
            edge_mode=edge_mode,
            edge_sensitivity=edge_sensitivity,
            edge_low=edge_low,
            edge_high=edge_high,
            clahe_clip=clahe_clip,
            blur_ksize=blur_ksize,
            edge_strength=edge_strength,
            negative=config.negative,
        )
    elif config.negative:
        image = converter.do_negative(image)

    if config.crop:
        image = _fast_crop_if_needed(image, config)

    image = converter.do_resize(image)
    section_width, section_height = converter.get_section_size(image)

    n_rows = image.height // section_height
    n_cols = image.width // section_width
    if n_rows == 0 or n_cols == 0:
        return ""

    if verbose:
        sys.stderr.write(
            f"[2/3] Vectorizando {n_cols}x{n_rows} caracteres (celda {section_width}x{section_height} px)...\n"
        )
        sys.stderr.flush()

    rgb, vis = _fast_rgba_and_visibility(image, config)
    h_use = n_rows * section_height
    w_use = n_cols * section_width
    rgb = rgb[:h_use, :w_use]
    vis = vis[:h_use, :w_use]

    # Reorganizar en bloques (n_rows, n_cols, box_size)
    vis_blocks = vis.reshape(n_rows, section_height, n_cols, section_width).transpose(0, 2, 1, 3)
    box_size = section_height * section_width
    vis_flat = vis_blocks.reshape(n_rows * n_cols, box_size)

    chars_lut, masks_T, _ = _get_shape_masks(section_width, section_height)

    # Producto matricial único para evaluar todas las formas en todas las celdas
    v_signed = np.where(vis_flat, 1.0, -1.0).astype(np.float32)
    scores = (box_size + (v_signed @ masks_T)) * (0.5 / box_size)  # (n_cells, 10)

    # Regla exacta de image2ascii: primer carácter con likeness > min_likeness, si no el máximo
    above = scores > config.min_likeness
    has_above = above.any(axis=1)
    chosen_idx = np.where(has_above, above.argmax(axis=1), scores.argmax(axis=1))

    # Micro-optimización idéntica a image2ascii: celdas totalmente vacías -> EMPTY_CHARACTER
    vis_counts = vis_flat.sum(axis=1)
    empty_cells = vis_counts == 0
    char_grid = chars_lut[chosen_idx]
    char_grid[empty_cells] = EMPTY_CHARACTER
    char_grid = char_grid.reshape(n_rows, n_cols)

    if verbose:
        sys.stderr.write("[3/3] Formateando salida...\n")
        sys.stderr.flush()

    if not config.color:
        lines = ["".join(row) for row in char_grid.tolist()]
        result = "<pre>" + "<br>".join(lines) + "</pre>" if is_html else "\n".join(lines)
    else:
        # Media RGB vectorizada de los píxeles visibles en cada celda
        rgb_blocks = (
            rgb.reshape(n_rows, section_height, n_cols, section_width, 3)
            .transpose(0, 2, 1, 3, 4)
            .reshape(n_rows * n_cols, box_size, 3)
        )
        rgb_sum = (rgb_blocks * vis_flat[:, :, None]).sum(axis=1, dtype=np.int32)
        safe_counts = np.maximum(vis_counts, 1)[:, None]
        cell_rgb = (rgb_sum // safe_counts).astype(np.uint8)  # (n_cells, 3)

        if is_html:
            out_parts = ["<pre>"]
            open_span = False
            last_rgb = (-1, -1, -1)
            rgb_grid = cell_rgb.reshape(n_rows, n_cols, 3)
            empty_grid = empty_cells.reshape(n_rows, n_cols)

            for r_idx in range(n_rows):
                if r_idx > 0:
                    out_parts.append("<br>")
                row_chars = char_grid[r_idx].tolist()
                row_rgb = rgb_grid[r_idx].tolist()
                row_empty = empty_grid[r_idx].tolist()
                for ch, rgb_val, is_empty in zip(row_chars, row_rgb, row_empty):
                    if not is_empty:
                        t_rgb = (rgb_val[0], rgb_val[1], rgb_val[2])
                        if t_rgb != last_rgb:
                            if open_span:
                                out_parts.append("</span>")
                            out_parts.append(f'<span style="color:#{t_rgb[0]:02x}{t_rgb[1]:02x}{t_rgb[2]:02x}">')
                            open_span = True
                            last_rgb = t_rgb
                    out_parts.append(ch)
            if open_span:
                out_parts.append("</span>")
            out_parts.append("</pre>")
            result = "".join(out_parts)
        else:
            ansi_idx_grid = _closest_ansi_indices(cell_rgb).reshape(n_rows, n_cols)
            empty_grid = empty_cells.reshape(n_rows, n_cols)
            out_lines = []
            last_code = -1

            for r_idx in range(n_rows):
                row_parts = []
                row_chars = char_grid[r_idx].tolist()
                row_ansi = ansi_idx_grid[r_idx].tolist()
                row_empty = empty_grid[r_idx].tolist()
                for ch, c_idx, is_empty in zip(row_chars, row_ansi, row_empty):
                    if not is_empty and c_idx != last_code:
                        row_parts.append(_ANSI_CODES[c_idx])
                        last_code = c_idx
                    row_parts.append(ch)
                out_lines.append("".join(row_parts))
            result = "\n".join(out_lines)

    if verbose:
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        sys.stderr.write(f"Completado en {elapsed_ms:.1f} ms ({n_cols}x{n_rows}).\n")
        sys.stderr.flush()

    return result


def build_config(
    *,
    width: int = 80,
    quality: int = 5,
    ratio: float = 2.0,
    color: bool = False,
    invert: bool = False,
    negative: bool = True,
    fill_all: bool = False,
    crop: bool = False,
    contrast: float = 1.0,
    brightness: float = 1.0,
    color_balance: float = 1.0,
    html: bool = False,
) -> Config:
    """Crea un objeto Config de image2ascii con los parámetros indicados."""
    config = Config()
    config.width = width
    config.quality = quality
    config.ratio = ratio
    config.color = color
    config.invert = invert
    config.negative = negative
    config.fill_all = fill_all
    config.crop = crop
    config.contrast = contrast
    config.brightness = brightness
    config.color_balance = color_balance
    config.formatter_class = HTMLFormatter if html else ANSIFormatter
    return config


def convert_image(
    input_path: Path,
    config: Config,
    output_path: Optional[Path] = None,
    *,
    width: Optional[int] = None,
    pixels_per_char: Optional[float] = None,
    scale: Optional[float] = None,
    fit_height: bool = True,
    live: bool = True,
    verbose: bool = False,
    preprocess: bool = True,
    edge_mode: str = "blend",
    edge_sensitivity: float = 0.5,
    edge_low: Optional[int] = None,
    edge_high: Optional[int] = None,
    clahe_clip: float = 2.0,
    blur_ksize: int = 3,
    edge_strength: float = 0.75,
) -> str:
    """
    Convierte un archivo de imagen a ASCII.
    Si se muestra en una terminal interactiva (sin `-o`) y `live=True`, permanece activo
    reescalando y rerenderizando la imagen en tiempo real cada vez que redimensionas la terminal.
    """
    if verbose:
        sys.stderr.write(f"Cargando imagen: {input_path}\n")
        sys.stderr.flush()

    converter = Image2ASCII(file=str(input_path), config=config)
    if converter.image is None:
        return ""

    # Modo archivo o salida única (no interactiva / `--once`)
    interactive_live = (
        live
        and output_path is None
        and width is None
        and pixels_per_char is None
        and sys.stdout.isatty()
    )

    if not interactive_live:
        config.width = _resolve_target_width(
            converter.image.width,
            converter.image.height,
            width=width,
            pixels_per_char=pixels_per_char,
            ratio=config.ratio,
            to_file=output_path is not None,
            fit_height=fit_height,
            scale=scale,
        )
        ascii_art = fast_render(
            converter,
            verbose=verbose,
            preprocess=preprocess,
            edge_mode=edge_mode,
            edge_sensitivity=edge_sensitivity,
            edge_low=edge_low,
            edge_high=edge_high,
            clahe_clip=clahe_clip,
            blur_ksize=blur_ksize,
            edge_strength=edge_strength,
        )
        if output_path is not None:
            if output_path.suffix.lower() in {".html", ".htm"}:
                html_content = (
                    "<!DOCTYPE html>\n<html lang=\"es\">\n<head>\n<meta charset=\"utf-8\">\n"
                    "<style>body{background:#111;color:#eee;font-family:monospace;line-height:1.0;}</style>\n"
                    "</head>\n<body>\n"
                    f"{ascii_art}\n"
                    "</body>\n</html>\n"
                )
                output_path.write_text(html_content, encoding="utf-8")
            else:
                output_path.write_text(ascii_art, encoding="utf-8")
            print(f"ASCII guardado en: {output_path}")
        else:
            print(ascii_art)
        return ascii_art

    # Modo reescalado en vivo adaptado a la terminal
    orig_image = converter.image
    cur_sens = edge_sensitivity
    cur_mode = edge_mode
    cur_scale = float(scale) if (scale is not None and scale > 0) else 1.0
    modes = ("blend", "only", "off")
    cached_prep: Optional[Image.Image] = None
    last_prep_key = None
    last_term_size: Optional[Tuple[int, int]] = None
    ascii_art = ""

    def _get_prepared() -> Image.Image:
        nonlocal cached_prep, last_prep_key
        prep_key = (cur_mode, round(cur_sens, 2), config.negative)
        if cached_prep is not None and prep_key == last_prep_key:
            return cached_prep
        img = orig_image
        if config.contrast != 1.0 or config.brightness != 1.0 or config.color_balance != 1.0:
            img = converter.do_enhance(img)
        if preprocess:
            img = preprocess_image(
                img,
                edge_mode=cur_mode,
                edge_sensitivity=cur_sens,
                edge_low=edge_low,
                edge_high=edge_high,
                clahe_clip=clahe_clip,
                blur_ksize=blur_ksize,
                edge_strength=edge_strength,
                negative=config.negative,
            )
        elif config.negative:
            img = converter.do_negative(img)
        if config.crop:
            img = _fast_crop_if_needed(img, config)
        cached_prep = img
        last_prep_key = prep_key
        return img

    try:
        sys.stdout.write("\x1b[?25l")
        sys.stdout.flush()
        needs_redraw = True

        while True:
            cur_term = _get_live_terminal_size()
            if cur_term != last_term_size:
                last_term_size = cur_term
                needs_redraw = True

            key = _poll_key()
            while key is not None:
                if key in ("q", "Q", "\x1b"):
                    return ascii_art
                elif key in ("+", "=", "]"):
                    cur_sens = min(1.0, round(cur_sens + 0.05, 2))
                    needs_redraw = True
                elif key in ("-", "_", "["):
                    cur_sens = max(0.0, round(cur_sens - 0.05, 2))
                    needs_redraw = True
                elif key in ("m", "M"):
                    cur_mode = modes[(modes.index(cur_mode) + 1) % len(modes)]
                    needs_redraw = True
                elif key in (",", "<", "z", "Z"):
                    cur_scale = max(0.1, round(cur_scale - 0.1, 2))
                    needs_redraw = True
                elif key in (".", ">", "x", "X"):
                    cur_scale = min(1.0, round(cur_scale + 0.1, 2))
                    needs_redraw = True
                elif key in ("r", "R"):
                    cur_scale = 1.0
                    needs_redraw = True
                key = _poll_key()

            if needs_redraw:
                prep_img = _get_prepared()
                # Deja 2 líneas libres (1 barra de estado + 1 margen) para evitar scroll
                term_cols, term_lines = cur_term
                max_w = max(1, term_cols - 1)
                max_h = max(1, term_lines - 2)
                if fit_height and prep_img.height > 0:
                    max_w_h = int(max_h * config.ratio * (prep_img.width / prep_img.height))
                    target_w = max(1, min(max_w, max_w_h))
                else:
                    target_w = max_w

                target_w = max(1, round(target_w * cur_scale))

                config.width = target_w
                converter.image = prep_img
                converter.reset()
                # Ya está preprocesada y con negative aplicado -> preprocess=False y negative temporal False
                saved_neg = config.negative
                config.negative = False
                try:
                    ascii_art = fast_render(converter, verbose=False, preprocess=False)
                finally:
                    config.negative = saved_neg

                out_lines = ascii_art.splitlines()
                out_h = len(out_lines)
                status = (
                    f"\x1b[0m\n"
                    f"{target_w}x{out_h} ({int(cur_scale * 100)}%) | "
                    f"bordes={cur_mode} sens={cur_sens:.2f} | "
                    f"[z/x] res  [+/-] sens  [m] modo  [q/Esc] salir\x1b[K"
                )
                sys.stdout.write("\x1b[2J\x1b[H" + ascii_art + status)
                sys.stdout.flush()
                needs_redraw = False

            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\n")
        sys.stdout.flush()

    return ascii_art


def convert_video(
    input_path: Path,
    config: Config,
    *,
    width: Optional[int] = None,
    pixels_per_char: Optional[float] = None,
    scale: Optional[float] = None,
    fit_height: bool = True,
    target_fps: Optional[float] = None,
    max_frames: Optional[int] = None,
    output_path: Optional[Path] = None,
    frames_dir: Optional[Path] = None,
    stream: bool = False,
    play_after: bool = False,
    loop: bool = False,
    verbose: bool = False,
    preprocess: bool = True,
    edge_mode: str = "blend",
    edge_sensitivity: float = 0.5,
    edge_low: Optional[int] = None,
    edge_high: Optional[int] = None,
    clahe_clip: float = 2.0,
    blur_ksize: int = 3,
    edge_strength: float = 0.75,
) -> Optional[Path]:
    """
    Convierte un vídeo (p. ej. MP4) fotograma a fotograma a ASCII.
    Modos:
      - Por defecto: guarda cada fotograma en `frames_dir` (`frame_00001.txt`, ... + `metadata.json`)
        listos para reproducción posterior con `--play`.
      - Si `output_path` termina en `.txt`: guarda todos los fotogramas en un único archivo `.txt`.
      - Si `stream=True`: reproduce en directo en la terminal sin guardar en disco.
    """
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        raise RuntimeError(f"No se pudo abrir el vídeo: {input_path}")

    source_fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    total_source_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    effective_fps = target_fps if target_fps and target_fps > 0 else source_fps
    frame_interval = max(1, round(source_fps / effective_fps)) if target_fps else 1
    actual_fps = source_fps / frame_interval
    frame_delay = 1.0 / actual_fps

    save_single_txt = (not stream) and (output_path is not None) and (output_path.suffix.lower() == ".txt")
    save_dir: Optional[Path] = None
    if not stream and not save_single_txt:
        save_dir = output_path if output_path is not None else (frames_dir or DEFAULT_FRAMES_DIR)
        save_dir.mkdir(parents=True, exist_ok=True)
        # Limpia fotogramas antiguos en la carpeta destino
        for old_frame in save_dir.glob("frame_*.txt"):
            old_frame.unlink(missing_ok=True)

    est_total = (total_source_frames + frame_interval - 1) // frame_interval if total_source_frames > 0 else 0
    if max_frames is not None and (est_total == 0 or max_frames < est_total):
        est_total = max_frames

    converter = Image2ASCII(config=config)
    saved_frames = []
    processed = 0
    frame_idx = 0
    last_term_size = None
    final_width = config.width
    t_start = time.monotonic()

    try:
        if stream:
            sys.stdout.write("\x1b[?25l")
            sys.stdout.flush()

        while True:
            ret, frame_bgr = cap.read()
            if not ret:
                if loop and stream and processed > 0:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    frame_idx = 0
                    continue
                break

            if frame_idx % frame_interval != 0:
                frame_idx += 1
                continue

            frame_start = time.monotonic()
            h_f, w_f = frame_bgr.shape[:2]

            # Al guardar fotogramas para reproducción posterior, adaptamos al tamaño de la terminal
            # salvo que el usuario haya pasado -w o -p explícitamente.
            target_w = _resolve_target_width(
                w_f,
                h_f,
                width=width,
                pixels_per_char=pixels_per_char,
                ratio=config.ratio,
                to_file=False,
                fit_height=fit_height,
                scale=scale,
            )
            config.width = target_w
            final_width = target_w

            # Redimensionado rápido con OpenCV antes de pasar a PIL RGBA
            pre_w = min(w_f, target_w * config.quality)
            if pre_w < w_f:
                pre_h = max(1, round(h_f * (pre_w / w_f)))
                frame_bgr = cv2.resize(frame_bgr, (pre_w, pre_h), interpolation=cv2.INTER_AREA)

            frame_rgba = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGBA)
            converter.image = Image.fromarray(frame_rgba)
            converter.reset()
            ascii_frame = fast_render(
                converter,
                verbose=False,
                preprocess=preprocess,
                edge_mode=edge_mode,
                edge_sensitivity=edge_sensitivity,
                edge_low=edge_low,
                edge_high=edge_high,
                clahe_clip=clahe_clip,
                blur_ksize=blur_ksize,
                edge_strength=edge_strength,
            )

            processed += 1
            frame_idx += 1

            if save_dir is not None:
                frame_file = save_dir / f"frame_{processed:05d}.txt"
                frame_file.write_text(ascii_frame, encoding="utf-8")
                elapsed_all = max(1e-6, time.monotonic() - t_start)
                speed = processed / elapsed_all
                if est_total > 0:
                    pct = min(100.0, (processed / est_total) * 100.0)
                    bar_len = 24
                    filled = int(bar_len * min(processed, est_total) / est_total)
                    bar = "#" * filled + "-" * (bar_len - filled)
                    sys.stderr.write(
                        f"\r[{bar}] {pct:5.1f}% (fotograma {processed}/{est_total}) | {speed:5.1f} fps"
                    )
                else:
                    sys.stderr.write(f"\rGenerados {processed} fotogramas | {speed:5.1f} fps")
                sys.stderr.flush()
            elif save_single_txt:
                saved_frames.append(f"=== FRAME {processed} ===\n{ascii_frame}")
                if verbose:
                    limit_txt = f"/{est_total}" if est_total else ""
                    sys.stderr.write(f"\rProcesando fotograma {processed}{limit_txt}...")
                    sys.stderr.flush()
            else:
                cur_term_size = _get_live_terminal_size()
                clear_seq = "\x1b[H\x1b[2J" if (processed == 1 or cur_term_size != last_term_size) else "\x1b[H"
                last_term_size = cur_term_size
                sys.stdout.write(clear_seq + ascii_frame + "\x1b[0m")
                sys.stdout.flush()

                elapsed = time.monotonic() - frame_start
                sleep_time = frame_delay - elapsed
                if sleep_time > 0:
                    time.sleep(sleep_time)

            if max_frames is not None and processed >= max_frames:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()
        if stream:
            sys.stdout.write("\x1b[0m\x1b[?25h\n")
            sys.stdout.flush()
        elif save_dir is not None or verbose:
            sys.stderr.write("\n")
            sys.stderr.flush()

    if save_dir is not None:
        metadata = {
            "source_video": str(input_path.resolve()),
            "frame_count": processed,
            "fps": round(actual_fps, 3),
            "source_fps": round(source_fps, 3),
            "width": final_width,
            "color": config.color,
            "edge_mode": edge_mode,
            "edge_sensitivity": edge_sensitivity,
        }
        (save_dir / "metadata.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        total_time = time.monotonic() - t_start
        print(
            f"{processed} fotogramas ASCII guardados en: {save_dir} "
            f"({actual_fps:.2f} FPS, generado en {total_time:.2f} s)."
        )
        print(f"Para reproducirlos: python ascii_converter.py --play \"{save_dir}\"")

        if play_after and processed > 0:
            play_ascii_frames(save_dir, target_fps=actual_fps, loop=loop)

        return save_dir

    if save_single_txt and output_path is not None:
        output_path.write_text("\n\n".join(saved_frames), encoding="utf-8")
        print(f"{processed} fotogramas ASCII guardados en: {output_path}")

    return None


def detect_media_type(path: Path, forced_type: Optional[str]) -> str:
    if forced_type:
        return forced_type
    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    raise ValueError(
        f"Extensión no reconocida ('{ext}'). Usa --type image o --type video para especificar el tipo."
    )


def find_repo_media() -> Optional[Path]:
    """Busca automáticamente una imagen (o vídeo) en la carpeta del repositorio."""
    repo_dir = Path(__file__).resolve().parent
    images = sorted(
        p for p in repo_dir.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    )
    if images:
        return images[0]
    videos = sorted(
        p for p in repo_dir.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    )
    if videos:
        return videos[0]
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convierte imágenes o vídeos a arte ASCII ultrarrápido adaptado a la terminal."
    )
    parser.add_argument(
        "input",
        type=Path,
        nargs="?",
        default=None,
        help="Ruta de la imagen o vídeo de entrada (opcional: si se omite, usa automáticamente la imagen del repositorio).",
    )
    parser.add_argument(
        "--type",
        choices=["image", "video"],
        default=None,
        help="Fuerza el tipo de entrada (por defecto se detecta por extensión).",
    )
    parser.add_argument(
        "-o", "--output",
        type=Path,
        default=None,
        help="Archivo de salida (.txt o .html para imágenes; .txt para vídeos). Si se omite, se adapta y muestra en terminal.",
    )
    parser.add_argument(
        "-w", "--width",
        type=int,
        default=None,
        help="Ancho fijo en caracteres (anula el ajuste automático a la terminal).",
    )
    parser.add_argument(
        "-p", "--pixels-per-char",
        type=float,
        default=None,
        help="Píxeles por carácter (p. ej. 1 o 2). Anula el ajuste automático a la terminal.",
    )
    parser.add_argument(
        "--fit-height",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Ajusta también al alto visible de la terminal para evitar scroll (activado por defecto; usa --no-fit-height para ocupar todo el ancho).",
    )
    parser.add_argument(
        "--live",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Mantiene la imagen abierta y la reescala en vivo al cambiar el tamaño de la terminal (usa --no-live para imprimir una sola vez y salir).",
    )
    parser.add_argument(
        "-q", "--quality",
        type=int,
        choices=range(1, 10),
        default=None,
        help="Calidad 1-9 (por defecto: 5 en imagen, 3 en vídeo).",
    )
    parser.add_argument("-r", "--ratio", type=float, default=2.0, help="Relación alto/ancho de carácter (por defecto: 2.0).")
    parser.add_argument("-c", "--color", action="store_true", help="Activa salida con colores ANSI/HTML.")
    parser.add_argument("--invert", action="store_true", help="Invierte los caracteres rellenos y vacíos.")
    parser.add_argument(
        "--negative",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Invierte los colores antes de convertir (activado por defecto; usa --no-negative para desactivarlo).",
    )
    parser.add_argument("--fill-all", action="store_true", help="Rellena todos los píxeles no transparentes.")
    parser.add_argument("--crop", action="store_true", help="Recorta bordes vacíos.")
    parser.add_argument("--contrast", type=float, default=1.0, help="Ajuste de contraste (1.0 = original).")
    parser.add_argument("--brightness", type=float, default=1.0, help="Ajuste de brillo (1.0 = original).")
    parser.add_argument("--color-balance", type=float, default=1.0, help="Balance de color (1.0 = original, 0.0 = B/N).")

    # Opciones de preprocesamiento y detección de bordes
    parser.add_argument(
        "--preprocess",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Activa el pipeline B/N + CLAHE + enfoque + detección de bordes antes de convertir (activado por defecto).",
    )
    parser.add_argument(
        "--edge-mode",
        choices=["blend", "only", "off"],
        default="blend",
        help="Modo de detección de bordes Canny: 'blend' (combina B/N + bordes, por defecto), 'only' (solo bordes), 'off' (sin bordes).",
    )
    parser.add_argument(
        "-s", "--edge-sensitivity",
        type=float,
        default=0.5,
        help="Sensibilidad de detección de bordes de 0.0 (solo bordes muy fuertes) a 1.0 (máximo detalle). Por defecto: 0.5.",
    )
    parser.add_argument("--edge-low", type=int, default=None, help="Umbral inferior de Canny (anula --edge-sensitivity si se especifica).")
    parser.add_argument("--edge-high", type=int, default=None, help="Umbral superior de Canny (anula --edge-sensitivity si se especifica).")
    parser.add_argument(
        "--edge-strength",
        type=float,
        default=0.75,
        help="Intensidad de mezcla de bordes en modo 'blend' (0.0 a 1.0, por defecto: 0.75).",
    )
    parser.add_argument(
        "--clahe-clip",
        type=float,
        default=2.0,
        help="Límite de contraste adaptativo CLAHE (0 para desactivar, por defecto: 2.0).",
    )
    parser.add_argument(
        "--blur",
        type=int,
        default=3,
        help="Tamaño del kernel de suavizado Gaussiano antes de Canny (impar, por defecto: 3).",
    )

    # Opciones de vídeo, fotogramas guardados y reproducción
    parser.add_argument(
        "--frames-dir",
        type=Path,
        default=DEFAULT_FRAMES_DIR,
        help=f"Carpeta donde se guardan los fotogramas ASCII de un vídeo (por defecto: '{DEFAULT_FRAMES_DIR.name}').",
    )
    parser.add_argument(
        "--play",
        nargs="?",
        const=DEFAULT_FRAMES_DIR,
        default=None,
        type=Path,
        help="Reproduce los fotogramas ASCII guardados en la carpeta indicada (o en 'frames_ascii' si se omite).",
    )
    parser.add_argument(
        "--play-after",
        action="store_true",
        help="Al terminar de convertir un vídeo a fotogramas, los reproduce automáticamente.",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="Reproduce el vídeo directamente en tiempo real sin guardar los fotogramas en disco.",
    )
    parser.add_argument("--fps", type=float, default=None, help="FPS objetivo al convertir o reproducir vídeo.")
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Multiplicador de velocidad al reproducir con --play (ej. 0.5 = lento, 2.0 = doble). Por defecto: 1.0.",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=None,
        help="Factor de escala de resolución al reproducir con --play (ej. 0.5 = mitad, 1.5 = más grande).",
    )
    parser.add_argument("--max-frames", type=int, default=None, help="Número máximo de fotogramas a procesar en vídeo.")
    parser.add_argument("--loop", action="store_true", help="Reproduce los fotogramas/vídeo en bucle en la terminal.")
    parser.add_argument("--menu", action="store_true", help="Abre el menú interactivo con selector de archivos de Windows.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Muestra el progreso y tiempo de generación.")

    return parser.parse_args()


def _pick_file_dialog(title: str = "Selecciona una imagen o vídeo") -> Optional[Path]:
    """Abre el selector nativo de archivos de Windows."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askopenfilename(
            title=title,
            initialdir=str(Path(__file__).resolve().parent),
            filetypes=[
                ("Imágenes y Vídeos", "*.png *.jpg *.jpeg *.bmp *.webp *.gif *.tiff *.mp4 *.avi *.mov *.mkv *.webm"),
                ("Imágenes", "*.png *.jpg *.jpeg *.bmp *.webp *.gif *.tiff"),
                ("Vídeos", "*.mp4 *.avi *.mov *.mkv *.webm *.flv *.wmv *.m4v"),
                ("Todos los archivos", "*.*"),
            ],
        )
        root.destroy()
        return Path(selected) if selected else None
    except Exception:
        raw = input("Ruta del archivo (Enter para cancelar): ").strip().strip('"')
        return Path(raw) if raw else None


def _pick_folder_dialog(title: str = "Selecciona la carpeta de fotogramas ASCII") -> Optional[Path]:
    """Abre el selector nativo de carpetas de Windows."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(
            title=title,
            initialdir=str(Path(__file__).resolve().parent),
        )
        root.destroy()
        return Path(selected) if selected else None
    except Exception:
        raw = input("Ruta de la carpeta (Enter para cancelar): ").strip().strip('"')
        return Path(raw) if raw else None


def _find_frame_dirs() -> list[Path]:
    """Detecta carpetas del repositorio que contengan fotogramas ASCII."""
    repo_dir = Path(__file__).resolve().parent
    found = []
    for p in sorted(repo_dir.iterdir()):
        if p.is_dir() and not p.name.startswith("."):
            if (p / "metadata.json").is_file() or (p / "frame_00001.txt").is_file():
                found.append(p)
    return found


def run_interactive_menu() -> int:
    """Menú interactivo para usar el conversor sin comandos de terminal."""
    settings = {
        "edge_mode": "blend",
        "edge_sensitivity": 0.5,
        "scale": 1.0,
        "speed": 1.0,
        "color": False,
        "negative": True,
        "loop": True,
    }

    while True:
        os.system("cls" if os.name == "nt" else "clear")
        print("==================================================")
        print("             ASCII PIECE - LAUNCHER               ")
        print("==================================================")
        print(
            f" Ajustes: bordes={settings['edge_mode']} | sens={settings['edge_sensitivity']:.2f} | "
            f"res={int(settings['scale'] * 100)}% | vel={settings['speed']:.2f}x | "
            f"color={'sí' if settings['color'] else 'no'}"
        )
        print("--------------------------------------------------")
        print("  [1] Abrir imagen o vídeo (.png, .jpg, .mp4...)")
        print("  [2] Reproducir fotogramas guardados")
        print("  [3] Cambiar ajustes (bordes, resolución, velocidad)")
        print("  [0] Salir")
        print("==================================================")

        choice = input("\nElige una opción: ").strip()

        if choice == "0":
            return 0

        if choice == "1":
            media_path = _pick_file_dialog()
            if media_path is None or not media_path.is_file():
                continue
            try:
                media_type = detect_media_type(media_path, None)
            except ValueError as exc:
                print(f"\nError: {exc}")
                input("Pulsa Enter para continuar...")
                continue

            config = build_config(
                width=80,
                quality=5 if media_type == "image" else 3,
                color=settings["color"],
                negative=settings["negative"],
            )

            if media_type == "image":
                convert_image(
                    media_path,
                    config,
                    scale=settings["scale"],
                    fit_height=True,
                    live=True,
                    preprocess=True,
                    edge_mode=settings["edge_mode"],
                    edge_sensitivity=settings["edge_sensitivity"],
                )
            else:
                out_dir = DEFAULT_FRAMES_DIR
                print(f"\nConvirtiendo '{media_path.name}' a fotogramas ASCII en '{out_dir.name}'...")
                convert_video(
                    media_path,
                    config,
                    scale=settings["scale"],
                    fit_height=True,
                    frames_dir=out_dir,
                    play_after=True,
                    loop=settings["loop"],
                    preprocess=True,
                    edge_mode=settings["edge_mode"],
                    edge_sensitivity=settings["edge_sensitivity"],
                )

        elif choice == "2":
            dirs = _find_frame_dirs()
            target_dir: Optional[Path] = None
            if dirs:
                print("\nCarpetas de fotogramas encontradas:")
                for i, d in enumerate(dirs, start=1):
                    print(f"  [{i}] {d.name}")
                print("  [E] Elegir otra carpeta con el explorador")
                sel = input("Selecciona (Enter = 1): ").strip().lower()
                if sel == "":
                    target_dir = dirs[0]
                elif sel == "e":
                    target_dir = _pick_folder_dialog()
                elif sel.isdigit() and 1 <= int(sel) <= len(dirs):
                    target_dir = dirs[int(sel) - 1]
            else:
                target_dir = _pick_folder_dialog()

            if target_dir is not None:
                try:
                    play_ascii_frames(
                        target_dir,
                        speed=settings["speed"],
                        scale=settings["scale"],
                        fit_terminal=True,
                        loop=settings["loop"],
                    )
                except FileNotFoundError as exc:
                    print(f"\nError: {exc}")
                    input("Pulsa Enter para continuar...")

        elif choice == "3":
            print("\nDeja vacío y pulsa Enter para mantener el valor actual:")
            m = input(f"  Modo de bordes [blend/only/off] ({settings['edge_mode']}): ").strip().lower()
            if m in ("blend", "only", "off"):
                settings["edge_mode"] = m

            s = input(f"  Sensibilidad bordes [0.0 - 1.0] ({settings['edge_sensitivity']}): ").strip()
            if s:
                try:
                    settings["edge_sensitivity"] = max(0.0, min(1.0, float(s)))
                except ValueError:
                    pass

            sc = input(f"  Escala de resolución [0.1 - 1.0] ({settings['scale']}): ").strip()
            if sc:
                try:
                    settings["scale"] = max(0.1, min(1.0, float(sc)))
                except ValueError:
                    pass

            sp = input(f"  Velocidad reproducción [ej. 0.5, 1.0, 2.0] ({settings['speed']}): ").strip()
            if sp:
                try:
                    settings["speed"] = max(0.05, min(16.0, float(sp)))
                except ValueError:
                    pass

            col = input(f"  Color ANSI [s/n] ({'s' if settings['color'] else 'n'}): ").strip().lower()
            if col in ("s", "si", "sí", "y"):
                settings["color"] = True
            elif col in ("n", "no"):
                settings["color"] = False


def main() -> int:
    # Habilita códigos ANSI en Windows
    colorama.init(autoreset=True)
    if os.name == "nt":
        os.system("")

    args = parse_args()

    if args.menu:
        return run_interactive_menu()

    # Modo reproducción de fotogramas previamente guardados
    if args.play is not None:
        try:
            play_ascii_frames(
                args.play,
                target_fps=args.fps,
                speed=args.speed,
                width=args.width,
                scale=args.scale,
                fit_terminal=args.fit_height,
                loop=args.loop,
            )
        except FileNotFoundError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.input is None:
        args.input = find_repo_media()
        if args.input is None:
            print(
                f"Error: no se encontró ninguna imagen o vídeo en '{Path(__file__).resolve().parent}'.",
                file=sys.stderr,
            )
            return 1

    if not args.input.is_file():
        print(f"Error: no se encontró el archivo '{args.input}'.", file=sys.stderr)
        return 1

    try:
        media_type = detect_media_type(args.input, args.type)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    quality = args.quality if args.quality is not None else (5 if media_type == "image" else 3)
    is_html = (
        media_type == "image"
        and args.output is not None
        and args.output.suffix.lower() in {".html", ".htm"}
    )

    config = build_config(
        width=args.width if args.width is not None else 80,
        quality=quality,
        ratio=args.ratio,
        color=args.color,
        invert=args.invert,
        negative=args.negative,
        fill_all=args.fill_all,
        crop=args.crop,
        contrast=args.contrast,
        brightness=args.brightness,
        color_balance=args.color_balance,
        html=is_html,
    )

    if media_type == "image":
        convert_image(
            args.input,
            config,
            output_path=args.output,
            width=args.width,
            pixels_per_char=args.pixels_per_char,
            scale=args.scale,
            fit_height=args.fit_height,
            live=args.live,
            verbose=args.verbose,
            preprocess=args.preprocess,
            edge_mode=args.edge_mode,
            edge_sensitivity=args.edge_sensitivity,
            edge_low=args.edge_low,
            edge_high=args.edge_high,
            clahe_clip=args.clahe_clip,
            blur_ksize=args.blur,
            edge_strength=args.edge_strength,
        )
    else:
        convert_video(
            args.input,
            config,
            width=args.width,
            pixels_per_char=args.pixels_per_char,
            scale=args.scale,
            fit_height=args.fit_height,
            target_fps=args.fps,
            max_frames=args.max_frames,
            output_path=args.output,
            frames_dir=args.frames_dir,
            stream=args.stream,
            play_after=args.play_after,
            loop=args.loop,
            verbose=args.verbose,
            preprocess=args.preprocess,
            edge_mode=args.edge_mode,
            edge_sensitivity=args.edge_sensitivity,
            edge_low=args.edge_low,
            edge_high=args.edge_high,
            clahe_clip=args.clahe_clip,
            blur_ksize=args.blur,
            edge_strength=args.edge_strength,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
