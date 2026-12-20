@echo off
setlocal

set "INSTALLER_URL=https://raw.githubusercontent.com/kuwa2005/herdr/master/distribution/install.ps1"
set "CURL_PROTOCOL=--proto =https --proto-redir =https --tlsv1.2"
if defined HERDR_INSTALLER_URL set "INSTALLER_URL=%HERDR_INSTALLER_URL%"
rem Plain HTTP is only for local test servers, and only when explicitly allowed.
if not "%HERDR_INSTALLER_ALLOW_LOOPBACK_HTTP%"=="1" goto download
rem A userinfo part (user@host) would let a loopback-looking prefix name another host.
if not "%INSTALLER_URL:@=%"=="%INSTALLER_URL%" goto download
set "URL_HEAD=%INSTALLER_URL:~0,17%"
set "URL_HEAD_V6=%INSTALLER_URL:~0,13%"
set "LOOPBACK_HTTP=--proto =http --max-redirs 0"
if /i "%URL_HEAD%"=="http://127.0.0.1:" set "CURL_PROTOCOL=%LOOPBACK_HTTP%"
if /i "%URL_HEAD%"=="http://127.0.0.1/" set "CURL_PROTOCOL=%LOOPBACK_HTTP%"
if /i "%URL_HEAD%"=="http://localhost:" set "CURL_PROTOCOL=%LOOPBACK_HTTP%"
if /i "%URL_HEAD%"=="http://localhost/" set "CURL_PROTOCOL=%LOOPBACK_HTTP%"
if /i "%URL_HEAD_V6%"=="http://[::1]:" set "CURL_PROTOCOL=%LOOPBACK_HTTP%"
if /i "%URL_HEAD_V6%"=="http://[::1]/" set "CURL_PROTOCOL=%LOOPBACK_HTTP%"
:download
set "INSTALLER_PATH=%TEMP%\herdr-install-%RANDOM%-%RANDOM%.ps1"

curl.exe --fail --silent --show-error --location --connect-timeout 30 --speed-limit 1024 --speed-time 30 %CURL_PROTOCOL% --output "%INSTALLER_PATH%" -- "%INSTALLER_URL%"
if errorlevel 1 (
    del /f /q "%INSTALLER_PATH%" >nul 2>&1
    exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%INSTALLER_PATH%" %*
set "INSTALLER_EXIT=%ERRORLEVEL%"
del /f /q "%INSTALLER_PATH%" >nul 2>&1
exit /b %INSTALLER_EXIT%
