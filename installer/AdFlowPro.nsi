; Bộ cài AdFlow Pro (bản desktop). Cài cho người dùng hiện tại, không cần quyền Administrator.
; Biên dịch: makensis -DVERSION=1.0.0-rc+abc1234 -DSRC=<dist/AdFlowPro> -DICON=<assets/adflow.ico> -DOUTFILE=<Setup.exe> AdFlowPro.nsi
; Dữ liệu khách (%LOCALAPPDATA%\AdFlowPro\data) không nằm trong thư mục cài, cài lại/gỡ đều không đụng tới.

Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user
ManifestDPIAware true

!ifndef VERSION
  !error "Thiếu -DVERSION"
!endif
!ifndef SRC
  !error "Thiếu -DSRC (thư mục dist/AdFlowPro)"
!endif
!ifndef ICON
  !error "Thiếu -DICON"
!endif
!ifndef OUTFILE
  !define OUTFILE "AdFlowPro-Setup.exe"
!endif

!define APPNAME "AdFlow Pro"
!define EXENAME "AdFlowPro.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AdFlowPro"
!define MUTEX_NAME "Local\AdFlowPro.SingleInstance"
!define WEBVIEW2_KEY "Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
!define WEBVIEW2_URL "https://go.microsoft.com/fwlink/p/?LinkId=2124703"

Name "${APPNAME}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\AdFlowPro"
; Không nhớ chỗ cài cũ: máy thật cài ở ổ D (HDD) mở lần đầu sau khi để lâu mất 35 giây, ổ C (SSD) 0,2 giây.
BrandingText "${APPNAME} ${VERSION}"
VIProductVersion "1.0.0.0"
VIAddVersionKey /LANG=0 "ProductName" "${APPNAME}"
VIAddVersionKey /LANG=0 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=0 "FileDescription" "Bo cai ${APPNAME}"
VIAddVersionKey /LANG=0 "FileVersion" "1.0.0.0"
VIAddVersionKey /LANG=0 "LegalCopyright" "AdFlow"

!include "MUI2.nsh"
!include "LogicLib.nsh"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\${EXENAME}"
!define MUI_FINISHPAGE_RUN_TEXT "Mở AdFlow Pro ngay"

!insertmacro MUI_PAGE_WELCOME
!define MUI_DIRECTORYPAGE_TEXT_TOP "Nên giữ thư mục mặc định trên ổ C (thường là ổ SSD). Cài vào ổ cứng HDD (thường là ổ D, E) làm AdFlow mở chậm 20–40 giây sau khi máy để lâu."
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Vietnamese"

; AdFlow đang mở thì giữ mutex này. Chép đè lúc app đang chạy sẽ hỏng file.
!macro WaitAppClosed
  ${Do}
    System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "${MUTEX_NAME}") p .r0'
    ${If} $0 == 0
      ${Break}
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p r0)'
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "AdFlow Pro đang mở.$\r$\n$\r$\nHãy đóng cửa sổ AdFlow Pro rồi bấm Thử lại (Retry)." IDRETRY +2
    Abort
  ${Loop}
!macroend

Function .onInit
  !insertmacro WaitAppClosed
FunctionEnd

Function un.onInit
  !insertmacro WaitAppClosed
FunctionEnd

Function CheckWebView2
  ReadRegStr $1 HKLM "SOFTWARE\WOW6432Node\${WEBVIEW2_KEY}" "pv"
  ${If} $1 == ""
  ${OrIf} $1 == "0.0.0.0"
    ReadRegStr $1 HKLM "SOFTWARE\${WEBVIEW2_KEY}" "pv"
  ${EndIf}
  ${If} $1 == ""
  ${OrIf} $1 == "0.0.0.0"
    ReadRegStr $1 HKCU "Software\${WEBVIEW2_KEY}" "pv"
  ${EndIf}
  ${If} $1 == ""
  ${OrIf} $1 == "0.0.0.0"
    MessageBox MB_YESNO|MB_ICONINFORMATION "Máy này chưa có Microsoft Edge WebView2 (miễn phí, của Microsoft).$\r$\n$\r$\nKhông có WebView2, AdFlow vẫn chạy nhưng mở trong trình duyệt thay vì cửa sổ riêng.$\r$\n$\r$\nMở trang tải WebView2 bây giờ?" IDNO +2
    ExecShell "open" "${WEBVIEW2_URL}"
  ${EndIf}
FunctionEnd

Section "AdFlow Pro" SecMain
  SetShellVarContext current
  ; Đã cài ở chỗ khác (vd ổ D): gỡ file chương trình cũ ở đó. Dữ liệu khách nằm ở %LOCALAPPDATA%\AdFlowPro, không đụng.
  ReadRegStr $R0 HKCU "${UNINST_KEY}" "InstallLocation"
  ${If} $R0 != ""
  ${AndIf} $R0 != "$INSTDIR"
  ${AndIf} ${FileExists} "$R0\${EXENAME}"
    DetailPrint "Gỡ bản cũ ở $R0"
    RMDir /r "$R0\_internal"
    Delete "$R0\${EXENAME}"
    Delete "$R0\GoCaiDat.exe"
    RMDir "$R0"
  ${EndIf}
  SetOutPath "$INSTDIR"
  ; Bỏ thư viện của bản trước để không lẫn file cũ.
  RMDir /r "$INSTDIR\_internal"
  File /r "${SRC}/*.*"
  WriteUninstaller "$INSTDIR\GoCaiDat.exe"

  CreateDirectory "$SMPROGRAMS\${APPNAME}"
  CreateShortCut "$SMPROGRAMS\${APPNAME}\${APPNAME}.lnk" "$INSTDIR\${EXENAME}" "" "$INSTDIR\${EXENAME}" 0
  CreateShortCut "$SMPROGRAMS\${APPNAME}\Gỡ cài đặt ${APPNAME}.lnk" "$INSTDIR\GoCaiDat.exe"
  CreateShortCut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\${EXENAME}" "" "$INSTDIR\${EXENAME}" 0

  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "AdFlow"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${EXENAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\GoCaiDat.exe"'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1

  ; Làm nóng: chạy app ở chế độ kiểm tra (nạp đủ thư viện rồi thoát, không mở cửa sổ).
  ; Lần đầu Windows Defender quét từng file mới cài mất 15–40 giây; làm ở đây thì khách bấm mở là vào ngay.
  DetailPrint "Đang chuẩn bị lần mở đầu tiên (có thể mất tới 1 phút)…"
  System::Call 'kernel32::SetEnvironmentVariableW(w "ADFLOW_SMOKE_TEST", w "1")'
  ExecWait '"$INSTDIR\${EXENAME}"' $0
  ; Bỏ biến môi trường để nút «Mở AdFlow Pro ngay» ở trang cuối mở app thật.
  System::Call 'kernel32::SetEnvironmentVariableW(w "ADFLOW_SMOKE_TEST", p 0)'
  DetailPrint "Chuẩn bị xong (mã $0)."

  Call CheckWebView2
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$DESKTOP\${APPNAME}.lnk"
  RMDir /r "$SMPROGRAMS\${APPNAME}"
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\${EXENAME}"
  Delete "$INSTDIR\GoCaiDat.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINST_KEY}"
  MessageBox MB_OK|MB_ICONINFORMATION "Đã gỡ AdFlow Pro.$\r$\n$\r$\nDữ liệu, giấy phép và kết nối TikTok vẫn giữ ở:$\r$\n$LOCALAPPDATA\AdFlowPro$\r$\nCài lại là dùng tiếp được."
SectionEnd
