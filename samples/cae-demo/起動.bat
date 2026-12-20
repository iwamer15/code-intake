@echo off
rem Start the CAE demo
cd /d "%~dp0"
py -3 main.py data\beam.csv
pause
