# IVideo Pro

Aplicación de escritorio en Python para descarga de vídeo en alta resolución (hasta 4K/8K), inspección fotograma a fotograma, exportación de clips en HD/MP4, creación de GIFs animados y generación de fondos de pantalla sin pérdida (con soporte opcional de escalado IA).

## Requisitos
- Python 3.10+
- [FFmpeg](https://ffmpeg.org/) instalado y agregado al `PATH` del sistema (`winget install ffmpeg`)

## Instalación y ejecución
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py