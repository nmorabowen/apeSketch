; .ape is apeSketch's own type: electron-builder's fileAssociations in
; package.json makes apeSketch its default handler (ADR 0014 decision 6).
;
; This file adds apeSketch to Explorer's "Open with" list for .json, for
; legacy .ape.json files: Windows matches associations on the last extension
; only, so those are .json to Explorer. We do NOT take over the default .json
; handler (ADR 0013 decision 6).

!macro customInstall
  WriteRegStr SHCTX "Software\Classes\apeSketch.Document" "" "apeSketch document"
  WriteRegStr SHCTX "Software\Classes\apeSketch.Document\DefaultIcon" "" "$INSTDIR\${APP_EXECUTABLE_FILENAME},0"
  WriteRegStr SHCTX "Software\Classes\apeSketch.Document\shell\open\command" "" '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" "%1"'
  WriteRegStr SHCTX "Software\Classes\.json\OpenWithProgids" "apeSketch.Document" ""
  WriteRegStr SHCTX "Software\Classes\Applications\${APP_EXECUTABLE_FILENAME}\SupportedTypes" ".json" ""
  ; Tell Explorer the association list changed.
  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, i 0, i 0)'
!macroend

!macro customUnInstall
  DeleteRegValue SHCTX "Software\Classes\.json\OpenWithProgids" "apeSketch.Document"
  DeleteRegKey SHCTX "Software\Classes\apeSketch.Document"
  DeleteRegKey SHCTX "Software\Classes\Applications\${APP_EXECUTABLE_FILENAME}"
  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, i 0, i 0)'
!macroend
