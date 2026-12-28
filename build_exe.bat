@echo off
cd /d "%~dp0"
py -m pip install --upgrade numpy matplotlib pyinstaller || goto :fail
py -m PyInstaller --noconfirm --clean --windowed --name FDS_Sapdo --add-data "fonts;fonts" --hidden-import matplotlib.backends.backend_pdf --hidden-import matplotlib.backends.backend_svg app.py || goto :fail
echo.
echo Done: %~dp0dist\FDS_Sapdo\FDS_Sapdo.exe
pause
exit /b 0
:fail
echo Build failed.
pause
exit /b 1
