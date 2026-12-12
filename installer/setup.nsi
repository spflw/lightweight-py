; Current-user-only setup for the verified x64 Python application.
Unicode true
RequestExecutionLevel user
ManifestDPIAware true
CRCCheck force
SetCompressor /SOLID lzma
!include "x64.nsh"

!ifndef PAYLOAD
  !error "Supply an already smoke-tested payload directory as PAYLOAD."
!endif
!ifndef SETUP_EXE
  !error "Supply an absolute SETUP_EXE destination."
!endif
!ifndef APP_VERSION
  !error "Supply the checked application version."
!endif

!define PRODUCT "Lightweight (Python)"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\FreeHand.Lightweight.Python"
Name "${PRODUCT}"
OutFile "${SETUP_EXE}"
InstallDir "$LOCALAPPDATA\Programs\FreeHand\Lightweight Python"
BrandingText "FreeHand"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${PRODUCT}"
VIAddVersionKey "FileDescription" "${PRODUCT} Windows x64 Setup"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "LegalCopyright" "See the bundled notices"

Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

!macro RequireDirectDirectory folder
  System::Call 'kernel32::GetFileAttributesW(w "${folder}") i.r0'
  ${If} $0 != -1
    IntOp $1 $0 & 0x410
    ${If} $1 != 0x10
      MessageBox MB_OK|MB_ICONSTOP "The installation path is not a normal directory." /SD IDOK
      SetErrorLevel 1
      Abort
    ${EndIf}
  ${EndIf}
!macroend

!macro CheckDestination
  !insertmacro RequireDirectDirectory "$LOCALAPPDATA\Programs"
  !insertmacro RequireDirectDirectory "$LOCALAPPDATA\Programs\FreeHand"
  !insertmacro RequireDirectDirectory "$INSTDIR"
!macroend

Function .onInit
  ${IfNot} ${IsNativeAMD64}
    MessageBox MB_OK|MB_ICONSTOP "This build requires Windows on an x64 (AMD64) computer." /SD IDOK
    SetErrorLevel 1
    Abort
  ${EndIf}
  SetShellVarContext current
  SetRegView 64
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\FreeHand\Lightweight Python"
  !insertmacro CheckDestination
FunctionEnd

Function un.onInit
  SetShellVarContext current
  SetRegView 64
  ${If} $INSTDIR != "$LOCALAPPDATA\Programs\FreeHand\Lightweight Python"
    MessageBox MB_OK|MB_ICONSTOP "This uninstaller must be run for its original installation path." /SD IDOK
    SetErrorLevel 1
    Abort
  ${EndIf}
  !insertmacro CheckDestination
FunctionEnd

Section "Install"
  SetOutPath "$INSTDIR"
  ClearErrors
  File "/oname=lightweight.exe" "${PAYLOAD}/lightweight-python-windows-x64.exe"
  File "${PAYLOAD}/LICENSE"
  File "${PAYLOAD}/THIRD_PARTY_NOTICES.md"
  File "${PAYLOAD}/DEPENDENCY_NOTICES.txt"
  File "${PAYLOAD}/NSIS-LICENSE.txt"
  IfErrors failed
  WriteUninstaller "$INSTDIR\uninstall.exe"
  IfErrors failed
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${PRODUCT}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\lightweight.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
  IfErrors failed
  SetOutPath "$PROFILE"
  CreateShortCut "$SMPROGRAMS\${PRODUCT}.lnk" "$INSTDIR\lightweight.exe"
  IfErrors failed
  Goto done
failed:
  SetErrorLevel 1
  Abort "Setup could not write the application, Start Menu shortcut or uninstall record."
done:
SectionEnd

Section "Uninstall"
  ClearErrors
  Delete "$INSTDIR\lightweight.exe"
  IfErrors busy
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\THIRD_PARTY_NOTICES.md"
  Delete "$INSTDIR\DEPENDENCY_NOTICES.txt"
  Delete "$INSTDIR\NSIS-LICENSE.txt"
  Delete "$SMPROGRAMS\${PRODUCT}.lnk"
  IfErrors busy
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
  IfErrors busy
  Delete "$INSTDIR\uninstall.exe"
  ; Never delete a private home or files left by the user.
  RMDir "$INSTDIR"
  Goto done
busy:
  SetErrorLevel 1
  Abort "Cannot remove all installed files. Close ${PRODUCT} and try again."
done:
SectionEnd
