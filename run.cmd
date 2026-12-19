@echo off
rem One-command launcher: sets up anything missing, then starts JARVIS.
rem Usage:  run          (from cmd or PowerShell: .\run)
rem         run -Setup   (force re-install of dependencies)
rem         run -Undo    (undo JARVIS's latest change to its own code, then start)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1" %*
