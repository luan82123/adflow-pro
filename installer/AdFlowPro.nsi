; Bộ cài AdFlow Pro (bản desktop). Cài cho người dùng hiện tại, không cần quyền Administrator.
; Biên dịch: makensis -DVERSION=2.0.0+abc1234 -DSRC=<dist/AdFlowPro> -DICON=<assets/adflow.ico> -DOUTFILE=<Setup.exe> AdFlowPro.nsi
; (V2 cũ) Version 2: lần đầu cài V2 trên máy đã có bản cũ thì xoá sạch bản cũ — gỡ chương trình cũ ở mọi chỗ đã biết và
; chuyển dữ liệu cũ (%LOCALAPPDATA%\AdFlowPro\data) sang thư mục sao lưu AdFlowPro-SAOLUU-v1-<thời gian> (không xoá hẳn).
; V3: dữ liệu có dấu adflow-v3.marker được giữ khi cài lại/tự cập nhật; dữ liệu bản trước chuyển sang AdFlowPro-SAOLUU-truoc-v3-<thời gian>.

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
VIProductVersion "3.0.0.0"
VIAddVersionKey /LANG=0 "ProductName" "${APPNAME}"
VIAddVersionKey /LANG=0 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=0 "FileDescription" "Bo cai ${APPNAME}"
VIAddVersionKey /LANG=0 "FileVersion" "3.0.0.0"
VIAddVersionKey /LANG=0 "LegalCopyright" "AdFlow"

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

!define DATA_DIR "$LOCALAPPDATA\AdFlowPro\data"
!define V3_MARKER "adflow-v3.marker"

; Version 3: «/UPDATE» = app tự cập nhật (chạy cùng /S): chờ app đóng không hỏi, cài đè giữ dữ liệu V3, rồi mở lại app.
Var UpdateMode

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
  ${If} $UpdateMode == "1"
    ; App vừa tự thoát để cập nhật: chờ tối đa ~60 giây, không hiện hộp thoại.
    StrCpy $8 0
    ${Do}
      System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "${MUTEX_NAME}") p .r0'
      ${If} $0 == 0
        ${Break}
      ${EndIf}
      System::Call 'kernel32::CloseHandle(p r0)'
      IntOp $8 $8 + 1
      ${If} $8 > 120
        Abort
      ${EndIf}
      Sleep 500
    ${Loop}
  ${EndIf}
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
  StrCpy $UpdateMode "0"
  ${GetParameters} $R9
  ClearErrors
  ${GetOptions} $R9 "/UPDATE" $R8
  ${IfNot} ${Errors}
    StrCpy $UpdateMode "1"
    SetSilent silent
  ${EndIf}
  !insertmacro WaitAppClosed
FunctionEnd

Function un.onInit
  StrCpy $UpdateMode "0"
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

; Gỡ chương trình AdFlow cũ trong một thư mục (chỉ khi thư mục đó đúng là chỗ cài AdFlow: có AdFlowPro.exe).
!macro RemoveOldProgram DIR
  ${If} "${DIR}" != ""
  ${AndIf} "${DIR}" != "$INSTDIR"
  ${AndIf} ${FileExists} "${DIR}\${EXENAME}"
    DetailPrint "Gỡ bản cũ ở ${DIR}"
    RMDir /r "${DIR}\_internal"
    Delete "${DIR}\${EXENAME}"
    Delete "${DIR}\GoCaiDat.exe"
    RMDir "${DIR}"
  ${EndIf}
!macroend

Section "AdFlow Pro" SecMain
  SetShellVarContext current
  ; 1) Gỡ mọi bản cũ đã biết: chỗ cài ghi trong registry, ổ D/E (bản V1 hay cài ở đó), chỗ mặc định nếu khác chỗ cài mới.
  ReadRegStr $R0 HKCU "${UNINST_KEY}" "InstallLocation"
  !insertmacro RemoveOldProgram "$R0"
  !insertmacro RemoveOldProgram "D:\AdFlowPro"
  !insertmacro RemoveOldProgram "E:\AdFlowPro"
  !insertmacro RemoveOldProgram "$LOCALAPPDATA\Programs\AdFlowPro"
  Delete "$DESKTOP\${APPNAME}.lnk"
  RMDir /r "$SMPROGRAMS\${APPNAME}"
  DeleteRegKey HKCU "${UNINST_KEY}"

  ; 2) Dữ liệu bản cũ (chưa có dấu V2) → chuyển sang thư mục sao lưu, máy như mới. Không xoá hẳn để còn lấy lại được.
  ; V3 làm mới hoàn toàn: dữ liệu bản trước (V1/V2, chưa có dấu V3) → thư mục sao lưu. Cập nhật V3→V3 giữ nguyên.
  ${If} ${FileExists} "${DATA_DIR}\*.*"
  ${AndIfNot} ${FileExists} "${DATA_DIR}\${V3_MARKER}"
    ${GetTime} "" "L" $1 $2 $3 $4 $5 $6 $7
    StrCpy $R1 "$LOCALAPPDATA\AdFlowPro-SAOLUU-truoc-v3-$3$2$1-$5$6$7"
    DetailPrint "Chuyển dữ liệu bản cũ sang $R1"
    Rename "${DATA_DIR}" "$R1"
    ${If} ${FileExists} "${DATA_DIR}\*.*"
      ; Không đổi tên được (file đang bị khoá) thì xoá hẳn để V2 bắt đầu sạch.
      RMDir /r "${DATA_DIR}"
    ${EndIf}
  ${EndIf}
  CreateDirectory "${DATA_DIR}"
  FileOpen $9 "${DATA_DIR}\${V3_MARKER}" w
  FileWrite $9 "AdFlow Pro Version 3 — dữ liệu từ bản này giữ nguyên khi cài lại và khi tự cập nhật."
  FileClose $9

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

  ${If} $UpdateMode == "1"
    ; Tự cập nhật xong: mở lại app cho khách.
    Exec '"$INSTDIR\${EXENAME}"'
  ${Else}
    Call CheckWebView2
  ${EndIf}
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
