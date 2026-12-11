@echo off
rem Isikute hulgiotsing: lohista CSV-fail selle faili peale.
rem Tulemus tekib sisendfaili korvale nimega <fail>_tulemus.csv
cd /d "%~dp0"
if "%~1"=="" (
  echo Lohista isikute CSV-fail ^(nimi;synnikuupaev;isikukood^) selle faili peale.
  pause
  exit /b 1
)
set PY=python
where python >nul 2>nul || set PY=py
%PY% -m pip install --quiet --disable-pip-version-check -r requirements.txt
%PY% -m pipeline.persons "%~1"
echo.
pause
