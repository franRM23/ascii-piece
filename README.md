# Conversor de Imágenes y Vídeos a ASCII (`image2ascii`)

Script en Python vectorizado con NumPy y OpenCV para convertir **imágenes** y **vídeos MP4** a arte ASCII casi al instante, con preprocesamiento en blanco y negro + detección de bordes Canny y adaptación automática al tamaño de la terminal.

## Uso con imágenes

```powershell
# Usa automáticamente la imagen del repositorio (test.jpeg)
.\.venv\Scripts\python.exe ascii_converter.py

# Con progreso y sensibilidad de bordes personalizada (0.0 a 1.0)
.\.venv\Scripts\python.exe ascii_converter.py --verbose -s 0.75

# Solo contornos/bordes
.\.venv\Scripts\python.exe ascii_converter.py --edge-mode only -s 0.7
```

## Uso con vídeos MP4 (fotogramas + reproducción posterior)

```powershell
# 1. Convertir un vídeo MP4 a una serie de fotogramas ASCII en frames_ascii/
.\.venv\Scripts\python.exe ascii_converter.py video.mp4

# Con FPS específicos, sensibilidad de bordes o carpeta personalizada
.\.venv\Scripts\python.exe ascii_converter.py video.mp4 --fps 20 -s 0.7 --frames-dir mis_frames

# 2. Reproducir los fotogramas guardados posteriormente
.\.venv\Scripts\python.exe ascii_converter.py --play
.\.venv\Scripts\python.exe ascii_converter.py --play mis_frames --loop --fps 24

# Convertir, guardar fotogramas y reproducir inmediatamente al terminar
.\.venv\Scripts\python.exe ascii_converter.py video.mp4 --play-after --loop

# Reproducir en directo sin guardar fotogramas en disco
.\.venv\Scripts\python.exe ascii_converter.py video.mp4 --stream
```

## Opciones principales
- `--frames-dir`: carpeta donde se guardan `frame_00001.txt`, ... y `metadata.json` (por defecto `frames_ascii`).
- `--play [CARPETA]`: reproduce una secuencia de fotogramas ASCII ya generada.
- `--play-after`: reproduce los fotogramas automáticamente al terminar la conversión.
- `--stream`: reproduce el vídeo en vivo sin guardar fotogramas.
- `-s, --edge-sensitivity`: sensibilidad de bordes Canny de `0.0` a `1.0` (por defecto `0.5`).
- `--edge-mode`: `blend` (B/N + bordes, por defecto), `only` (solo bordes) u `off`.
- `--fps`, `--max-frames`, `--loop`: control de velocidad, límite de fotogramas y bucle.
- `-w, --width` / `-p, --pixels-per-char`: anulan el ajuste automático a la terminal.
- `-v, --verbose`: muestra progreso y tiempos de generación.
