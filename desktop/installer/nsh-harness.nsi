; Syntax harness for installer.nsh -- compiled by package-all.ps1 preflight (~2s)
; so an NSIS typo is not discovered 17 minutes into [4/5] electron-builder.
; Keep this file pure ASCII; installer.nsh itself is UTF-8 with BOM.
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "installer.nsh"

Name "skb-nsh-harness"
OutFile "skb-nsh-check.exe"
InstallDir "$PROGRAMFILES\skb-nsh-harness"

Function .onInit
  !insertmacro customInit
FunctionEnd

Function un.onInit
  !insertmacro customUnInit
FunctionEnd

Section "install"
  WriteUninstaller "$INSTDIR\uninst.exe"
  DetailPrint "harness"
SectionEnd

Section "un.install"
  DetailPrint "harness uninstall"
SectionEnd
