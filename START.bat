@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "TMPF="
set "EXIT_CODE=0"
set "RC=0"
set "DASH_PORT=8765"
if defined PORT set "DASH_PORT=%PORT%"
set "DASH_URL=http://127.0.0.1:%DASH_PORT%"
if not defined TEMP set "TEMP=%ROOT%data\work"

if /i "%~1"=="--help" goto show_help
if /i "%~1"=="/?" goto show_help
if /i "%~1"=="-h" goto show_help

if not exist "%PY%" goto err_no_venv
"%PY%" --version >nul 2>&1
if errorlevel 1 goto err_no_venv
if not exist "%ROOT%config\config.yaml" goto err_no_config

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not "%~1"=="" goto arg_mode
goto menu

:show_help
echo Cach dung START.bat:
echo   START.bat                 Mo menu tuong tac
echo   START.bat "URL|ID"        Chay batch voi link/ID (ho tro keo-tha)
echo   START.bat "file.txt"      Chay batch voi file URL (ho tro keo-tha)
echo   START.bat --help          Hien tro giup nay
echo Bien moi truong tuy chon: PORT=8765
endlocal
exit /b 0

:err_no_venv
echo [LOI] Khong tim thay Python trong .venv: "%PY%"
echo Hay tao venv va cai requirements truoc:
echo   py -3.11 -m venv .venv
echo   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
set "EXIT_CODE=1"
goto fatal

:err_no_config
echo [LOI] Khong tim thay config\config.yaml.
echo Hay tao config truoc bang lenh:
echo   "%PY%" -m cn2yt init
set "EXIT_CODE=2"
goto fatal

:menu
set "EXIT_CODE=0"
echo.
echo ============================================
echo   CN2YT - Chay nhanh
echo ============================================
echo   [1] Mo Dashboard (dan link truc tiep tren giao dien)
echo   [2] Nhap/dan nhieu dong link (ket thuc bang dong trong)
echo   [3] Chon file .txt chua link
echo   [4] Thoat
set "choice="
set /p "choice=Chon [1-4]: "
if "%choice%"=="1" goto open_dashboard
if "%choice%"=="2" goto menu_paste
if "%choice%"=="3" goto menu_file
if "%choice%"=="4" goto menu_exit
echo Lua chon khong hop le. Vui long chon 1, 2, 3 hoac 4.
goto menu

:menu_exit
echo Tam biet.
endlocal
exit /b 0

:open_dashboard
netstat -ano -p tcp | findstr /C:":%DASH_PORT% " | findstr /I /C:"LISTENING" >nul 2>&1
if not errorlevel 1 goto dash_ready
echo Dashboard chua chay. Dang khoi dong cua so minimized...
start "cn2yt-dashboard" /min "%PY%" -m cn2yt dashboard --no-browser --port %DASH_PORT%
set /a WAIT=0
:wait_dashboard
netstat -ano -p tcp | findstr /C:":%DASH_PORT% " | findstr /I /C:"LISTENING" >nul 2>&1
if not errorlevel 1 goto dash_ready
set /a WAIT+=1
if %WAIT% GEQ 20 goto dash_timeout
ping -n 2 127.0.0.1 >nul
goto wait_dashboard

:dash_timeout
echo [LOI] Dashboard khong san sang tai %DASH_URL% sau 20 giay.
echo Kiem tra port %DASH_PORT% co bi chiem hay cua so dashboard bao loi.
pause
goto menu

:dash_ready
start "" "%DASH_URL%"
echo Dashboard san sang: %DASH_URL%
echo Dan link hoac .txt vao o Them video tren giao dien
pause
goto menu

:menu_paste
set "TMPF=%TEMP%\cn2yt_start_%RANDOM%_%RANDOM%.txt"
if exist "%TMPF%" goto menu_paste
set "HAS_CONTENT=0"
echo Nhap/dan tung dong link/ID. Nhan Enter tren dong trong de ket thuc.
:read_lines
set "LINE="
set /p "LINE=Link/ID: "
if not defined LINE goto line_blank
set "CN2YT_TMP=%TMPF%"
set "CN2YT_LINE=%LINE%"
"%PY%" -X utf8 -c "import os; f=open(os.environ['CN2YT_TMP'],'a',encoding='utf-8'); f.write(os.environ.get('CN2YT_LINE','')+chr(10)); f.close()"
if errorlevel 1 goto err_tmp_write
set "HAS_CONTENT=1"
goto read_lines

:line_blank
if "%HAS_CONTENT%"=="0" goto no_content
set "CN2YT_TMP="
set "CN2YT_LINE="
set "src=%TMPF%"
goto batch

:no_content
echo Chua co noi dung. Hay nhap it nhat mot dong link/ID.
goto read_lines

:menu_file
set "fp="
set /p "fp=Nhap duong dan file .txt (co the keo-tha file vao cua so): "
if not defined fp goto menu_file
set "fp=%fp:"=%"
if not exist "%fp%" goto err_file_missing
if exist "%fp%\*" goto err_file_dir
set "src=%fp%"
goto batch

:err_file_missing
echo [LOI] Khong tim thay file: "%fp%"
pause
goto menu

:err_file_dir
echo [LOI] Duong dan khong phai file: "%fp%"
pause
goto menu

:arg_mode
set "ARG=%~1"
if exist "%ARG%" goto arg_file
set "CN2YT_ARG=%ARG%"
"%PY%" -X utf8 -c "import os,sys; from cn2yt.link_parser import parse_video_ids; sys.exit(0 if parse_video_ids(os.environ.get('CN2YT_ARG','')).entries else 1)" >nul 2>&1
if errorlevel 1 goto err_arg_invalid
set "TMPF=%TEMP%\cn2yt_start_%RANDOM%_%RANDOM%.txt"
if exist "%TMPF%" goto arg_mode
set "CN2YT_TMP=%TMPF%"
set "CN2YT_ARG=%ARG%"
"%PY%" -X utf8 -c "import os; from pathlib import Path; Path(os.environ['CN2YT_TMP']).write_text(os.environ.get('CN2YT_ARG','').strip()+chr(10),encoding='utf-8')"
if errorlevel 1 goto err_tmp_write
set "CN2YT_ARG="
set "CN2YT_TMP="
set "src=%TMPF%"
goto batch

:arg_file
if exist "%ARG%\*" goto err_arg_dir
set "src=%ARG%"
goto batch

:err_arg_dir
echo [LOI] Duong dan khong phai file: "%ARG%"
set "EXIT_CODE=2"
goto fatal

:err_arg_invalid
echo [LOI] Tham so khong phai file ton tai, link hay ID hop le: "%ARG%"
set "EXIT_CODE=2"
goto fatal

:err_tmp_write
echo [LOI] Khong ghi duoc file tam trong TEMP.
set "EXIT_CODE=1"
goto fatal

:batch
echo.
echo BUOC 1/3: Dry-run (mo phong - khong tai/khong upload)
"%PY%" -m cn2yt batch --source douyin --urls-file "%src%" --dry-run
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto dryrun_failed

echo.
echo BUOC 2/3: Xac nhan quyen su dung
echo CANH BAO: YouTube ap dung chinh sach Reused Content.
echo Chi approve neu ban da tu xac minh quyen su dung/tai ban cho tung video.
set "ans="
set /p "ans=Approve va chay full pipeline? (y/N): "
if /i not "%ans%"=="y" goto cleanup

echo.
echo BUOC 3/3: Approve + Full pipeline
"%PY%" -m cn2yt batch-approve --source douyin --urls-file "%src%" --yes
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto approve_failed
"%PY%" -m cn2yt batch --source douyin --urls-file "%src%"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto pipeline_failed

echo.
echo HOAN THANH
echo Thu muc final: data\final\douyin\
echo Dashboard: %DASH_URL%
goto cleanup

:dryrun_failed
echo.
echo [LOI] Dry-run that bai (ma loi %RC%). Khong tu dong approve.
echo Hay xem output phia tren de xu ly loi.
set "EXIT_CODE=1"
goto cleanup

:approve_failed
echo.
echo [LOI] Approve that bai (ma loi %RC%). Khong chay full pipeline.
set "EXIT_CODE=1"
goto cleanup

:pipeline_failed
echo.
echo [LOI] Full pipeline ket thuc voi ma loi %RC%. Hay xem output phia tren.
set "EXIT_CODE=1"
goto cleanup

:fatal
if defined TMPF if exist "%TMPF%" del /f /q "%TMPF%" >nul 2>&1
set "TMPF="
set "CN2YT_TMP="
set "CN2YT_LINE="
set "CN2YT_ARG="
echo.
pause
endlocal & exit /b %EXIT_CODE%

:cleanup
if defined TMPF if exist "%TMPF%" del /f /q "%TMPF%" >nul 2>&1
set "TMPF="
set "CN2YT_TMP="
set "CN2YT_LINE="
set "CN2YT_ARG="
echo.
pause
if "%~1"=="" goto menu_after_cleanup
endlocal & exit /b %EXIT_CODE%

:menu_after_cleanup
set "ans="
set "choice="
set "EXIT_CODE=0"
goto menu
