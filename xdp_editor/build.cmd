@echo off
setlocal
cd /d "%~dp0"
"%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /r:Accessibility.dll /r:System.Web.Extensions.dll /out:XdpAccessible.exe XdpAccessible.cs
if errorlevel 1 exit /b 1
"%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /define:OPERATOR /target:exe /r:Accessibility.dll /r:System.Web.Extensions.dll /r:System.Windows.Forms.dll /out:XdpOperator.exe XdpAccessible.cs
