@echo off
title OptiSIX Graphics Configurator V2
cd /d "%~dp0"
py -3 OptiSIX_Configurator.py
if errorlevel 1 python OptiSIX_Configurator.py
if errorlevel 1 pause
