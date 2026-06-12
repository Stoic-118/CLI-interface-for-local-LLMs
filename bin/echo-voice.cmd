@echo off
REM Echo launcher template. install.ps1 replaces __PY__ and __APP__ with real paths.
setlocal
"__PY__" "__APP__" --mode voice %*
