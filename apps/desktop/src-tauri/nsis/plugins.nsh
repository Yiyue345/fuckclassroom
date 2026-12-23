; The hooks include is parsed before Tauri declares its pages and variables.
!include "nsDialogs.nsh"
!if ! /FileExists "${TAURIDIR}\resources\runtime\official\index.json"
  !error "Run scripts/stage_desktop_plugins.py before bundling"
!endif

Var FCSelection
Var FCClass
Var FCProcess
Var FCAsr
Var FCOcr
Var FCAi
Var FCAttend
Var FCCourse
Var FCLab

Page custom FCPluginPage FCPluginLeave

!macro FCBox handle id y cn en
  ${If} $LANGUAGE = 2052
    ${NSD_CreateCheckbox} 6u ${y} 284u 12u "${cn}"
  ${Else}
    ${NSD_CreateCheckbox} 6u ${y} 284u 12u "${en}"
  ${EndIf}
  Pop ${handle}
  ${StrLoc} $0 "$FCSelection" " ${id} " ">"
  ${If} $FCSelection == ""
  ${OrIf} $0 != ""
    ${NSD_Check} ${handle}
  ${EndIf}
  ${NSD_OnClick} ${handle} FCDependencies
!macroend

!macro FCRead handle id
  ${NSD_GetState} ${handle} $0
  ${If} $0 = ${BST_CHECKED}
    StrCpy $FCSelection "$FCSelection${id} "
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREFINISHPAGE
Function FCPluginPage
  ${If} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    Abort
  ${EndIf}
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${If} $LANGUAGE = 2052
    !insertmacro MUI_HEADER_TEXT "选择插件" "首次启动时离线安装所选插件及其依赖。取消勾选不会移除已有插件。"
  ${Else}
    !insertmacro MUI_HEADER_TEXT "Choose plugins" "New plugins are installed offline on first launch. Existing plugins are kept."
  ${EndIf}
  !insertmacro FCBox $FCClass classroom 0u "课程录播" "Classroom recordings"
  !insertmacro FCBox $FCProcess processing 14u "文字提取与输出（依赖课程录播）" "Text extraction (requires Classroom)"
  !insertmacro FCBox $FCAsr transcription 28u "本地语音转写（依赖文字提取）" "Speech recognition (requires Text extraction)"
  !insertmacro FCBox $FCOcr ocr 42u "PPT 文字识别（依赖文字提取）" "Slide OCR (requires Text extraction)"
  !insertmacro FCBox $FCAi ai_summary 56u "AI 课程总结（依赖文字提取）" "AI summary (requires Text extraction)"
  !insertmacro FCBox $FCAttend attendance 70u "签到与课堂派（依赖课程录播）" "Attendance (requires Classroom)"
  !insertmacro FCBox $FCCourse course_selection 84u "本科选课" "Course selection"
  !insertmacro FCBox $FCLab lab_selection 98u "实验课选课" "Lab selection"
  ${If} $LANGUAGE = 2052
    ${NSD_CreateButton} 6u 118u 62u 16u "全选"
    Pop $0
    ${NSD_CreateButton} 74u 118u 76u 16u "全部取消"
  ${Else}
    ${NSD_CreateButton} 6u 118u 62u 16u "Select all"
    Pop $0
    ${NSD_CreateButton} 74u 118u 76u 16u "Clear all"
  ${EndIf}
  Pop $1
  ${NSD_OnClick} $0 FCSelectAll
  ${NSD_OnClick} $1 FCSelectNone
  nsDialogs::Show
FunctionEnd

Function FCSelectAll
  Pop $0
  ${NSD_Check} $FCClass
  ${NSD_Check} $FCProcess
  ${NSD_Check} $FCAsr
  ${NSD_Check} $FCOcr
  ${NSD_Check} $FCAi
  ${NSD_Check} $FCAttend
  ${NSD_Check} $FCCourse
  ${NSD_Check} $FCLab
FunctionEnd

Function FCSelectNone
  Pop $0
  ${NSD_Uncheck} $FCClass
  ${NSD_Uncheck} $FCProcess
  ${NSD_Uncheck} $FCAsr
  ${NSD_Uncheck} $FCOcr
  ${NSD_Uncheck} $FCAi
  ${NSD_Uncheck} $FCAttend
  ${NSD_Uncheck} $FCCourse
  ${NSD_Uncheck} $FCLab
FunctionEnd

Function FCDependencies
  Pop $0
  ${NSD_GetState} $0 $1
  ${If} $1 = ${BST_CHECKED}
    ${If} $0 = $FCAsr
    ${OrIf} $0 = $FCOcr
    ${OrIf} $0 = $FCAi
      ${NSD_Check} $FCProcess
      ${NSD_Check} $FCClass
    ${ElseIf} $0 = $FCProcess
    ${OrIf} $0 = $FCAttend
      ${NSD_Check} $FCClass
    ${EndIf}
  ${Else}
    ${If} $0 = $FCClass
      ${NSD_Uncheck} $FCProcess
      ${NSD_Uncheck} $FCAttend
    ${EndIf}
    ${If} $0 = $FCClass
    ${OrIf} $0 = $FCProcess
      ${NSD_Uncheck} $FCAsr
      ${NSD_Uncheck} $FCOcr
      ${NSD_Uncheck} $FCAi
    ${EndIf}
  ${EndIf}
FunctionEnd

Function FCPluginLeave
  StrCpy $FCSelection " "
  !insertmacro FCRead $FCClass classroom
  !insertmacro FCRead $FCProcess processing
  !insertmacro FCRead $FCAsr transcription
  !insertmacro FCRead $FCOcr ocr
  !insertmacro FCRead $FCAi ai_summary
  !insertmacro FCRead $FCAttend attendance
  !insertmacro FCRead $FCCourse course_selection
  !insertmacro FCRead $FCLab lab_selection
FunctionEnd
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ${If} ${Silent}
  ${OrIf} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    StrCpy $FCSelection "auto"
  ${EndIf}
  ClearErrors
  FileOpen $0 "$INSTDIR\resources\runtime\official\pending.txt" w
  IfErrors fc_failed
  FileWrite $0 "$FCSelection"
  FileClose $0
  IfErrors fc_failed fc_done
  fc_failed:
    Abort "Could not save plugin selection."
  fc_done:
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  Delete "$INSTDIR\resources\runtime\official\pending.txt"
!macroend
