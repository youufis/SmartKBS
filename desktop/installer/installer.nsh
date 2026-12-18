; ═══════════════════════════════════════════════════════════════
; SmartKBS 安装器钩子：升级 / 覆盖安装 / 卸载 前抢救用户数据
;
; 背景：v9.0.0 及更早把两个数据库、system_config.json 和**全部内容目录**放在
; 安装目录里（resources\backend\_internal\...）。electron-builder 会先清空旧安装
; 目录（升级时跑旧版卸载器 RMDir /r $INSTDIR），数据在被应用读到之前就已删除 ——
; 光靠应用内的启动迁移救不回来，必须在安装器动手之前先复制出来。
;
; 复制到 Electron 的用户数据目录（应用运行时就读这里，DATA_DIR=%APPDATA%\smartkbs-desktop）：
;   backend\{smartkb.db,questions.db}        ← 两个库（含 -wal/-shm 旁文件，必须同批）
;   system_config.json                       ← 系统配置（含 API Key）
;   question_media\ temp_uploads\            ← 上传的配图/音频/白板素材/临时件
;   root\ stu\ ChatHistory\                  ← ★ 教师 HTML 页面与学生画像/作业/聊天记录
;     （2026-11-03 补：第一版钩子漏了这三类，升级后"名单成绩都在、点开页面和附件全 404"）
;   whiteboard_assets\                       ← 更早期的顶层白板素材，并入 question_media 下
;
; 四条铁律：
;   1. 只复制、绝不删除、绝不覆盖目标已存在的文件（老用户已迁移过的不能被旧数据盖掉）；
;      内容目录按"整类缺失才补"，避免把用户已删除的文件从旧副本复活回来；
;   2. 每一类各自判断 —— 以前整段以"旧安装目录里有 smartkb.db"为总开关，于是
;      只有配置/只有配图/只有 stu 的机器一律不救；
;   3. 任何一步失败都不阻断安装（复制失败只是少救一份，不弹错误）；
;   4. 目录名 smartkbs-desktop 来自 desktop/package.json 的 name，
;      与 Electron app.getPath('userData') 一致，改名时必须同步这里。
;
; 三个容易踩的实现约束（都真踩过）：
;   · 整段必须写在宏里，不要拆成独立 Function —— 卸载器编译那一趟没有引用点，
;     会触发 NSIS warning 6010，而 electron-builder 把警告当错误；
;   · 本文件不能放 desktop\build\ —— 那是 PyInstaller 的 --workpath，
;     package-all.ps1 每轮都会 Remove-Item 整个目录，脚本会被一起删掉；
;   · 不要在"目标库已存在"时单独拷旧库的 -wal/-shm：旁文件配不上主库就是损坏。
;     （第一版钩子正是这个写法，现已改为主库与旁文件同批复制。）
;
; 本文件不在版本库里（.gitignore 排除 desktop/），换打包机前务必整体拷走。
; ═══════════════════════════════════════════════════════════════

; ── 内容目录：整类缺失才补 ──
; 为什么不是"逐文件补缺失"：旧安装目录里的副本迁移后并不删除（只读源不删源），会永久留着；
; 逐文件补 = 用户在应用里删掉的教师页面 / 学生画像，下一次覆盖安装又被复活。
; 实测踩到：删掉 stu\s001\me.png 后二次覆盖安装，旧副本被补回来（见 docs 实施记录场景 B）。
; 所以目标目录里只要有自己的文件，整类就不动；只有目标完全没有这一类时才搬。
; robocopy 退出码 0-7 都是成功，不看返回值，失败也不影响安装。
!macro _SKB_MERGE_DIR SRC DST
  ${If} ${FileExists} "${SRC}\*.*"
  ${AndIfNot} ${FileExists} "${DST}\*.*"
    DetailPrint "[SmartKBS] 补内容目录 ${DST}"
    ExecWait '"$SYSDIR\robocopy.exe" "${SRC}" "${DST}" /E /XC /XN /XO /R:0 /W:0 /NFL /NDL /NJH /NJS' $0
  ${EndIf}
!macroend

; ── 单个库文件：目标已有主库就整组跳过（旁文件也不动，避免错配） ──
!macro _SKB_RESUME_DB NAME
  ${If} ${FileExists} "$R8\backend\${NAME}.db"
  ${AndIfNot} ${FileExists} "$R7\backend\${NAME}.db"
    CreateDirectory "$R7\backend"
    CopyFiles /SILENT "$R8\backend\${NAME}.db" "$R7\backend\"
    StrCpy $R5 "1"
    ${If} ${FileExists} "$R8\backend\${NAME}.db-wal"
      CopyFiles /SILENT "$R8\backend\${NAME}.db-wal" "$R7\backend\"
    ${EndIf}
    ${If} ${FileExists} "$R8\backend\${NAME}.db-shm"
      CopyFiles /SILENT "$R8\backend\${NAME}.db-shm" "$R7\backend\"
    ${EndIf}
    DetailPrint "[SmartKBS] 已抢救数据库 ${NAME}.db"
  ${EndIf}
!macroend

; ── 从一个候选旧安装根抢救（$R7=用户数据目录，$R8=旧根，$R5=是否动过东西） ──
!macro _SKB_RESCUE_FROM ROOT
  StrCpy $R8 "${ROOT}"

  !insertmacro _SKB_RESUME_DB smartkb
  !insertmacro _SKB_RESUME_DB questions

  ; ── 系统配置（含 API Key）：v9.0.0 及更早放 backend\ 下，更早期放根目录 ──
  ${If} ${FileExists} "$R7\system_config.json"
  ${ElseIf} ${FileExists} "$R8\backend\system_config.json"
    CopyFiles /SILENT "$R8\backend\system_config.json" "$R7\"
    StrCpy $R5 "1"
    DetailPrint "[SmartKBS] 已抢救系统配置"
  ${ElseIf} ${FileExists} "$R8\system_config.json"
    CopyFiles /SILENT "$R8\system_config.json" "$R7\"
    StrCpy $R5 "1"
    DetailPrint "[SmartKBS] 已抢救系统配置（根目录旧位置）"
  ${EndIf}

  ; ── 内容目录（只补缺失） ──
  !insertmacro _SKB_MERGE_DIR "$R8\question_media"   "$R7\question_media"
  !insertmacro _SKB_MERGE_DIR "$R8\temp_uploads"     "$R7\temp_uploads"
  !insertmacro _SKB_MERGE_DIR "$R8\root"             "$R7\root"
  !insertmacro _SKB_MERGE_DIR "$R8\stu"              "$R7\stu"
  !insertmacro _SKB_MERGE_DIR "$R8\ChatHistory"      "$R7\ChatHistory"
  !insertmacro _SKB_MERGE_DIR "$R8\whiteboard_assets" "$R7\question_media\whiteboard_assets"
  ; 旧版节点身份也接回来，避免升级后 config_sync 上报串号（目标已存在则不动）
  ${If} ${FileExists} "$R8\backend\.node_id"
  ${AndIfNot} ${FileExists} "$R7\backend\.node_id"
    CreateDirectory "$R7\backend"
    CopyFiles /SILENT "$R8\backend\.node_id" "$R7\backend\"
  ${EndIf}
!macroend

; ── 整段抢救流程（安装前 / 卸载前共用） ──
!macro _SKB_RESCUE_ALL
  StrCpy $R7 "$APPDATA\smartkbs-desktop"
  StrCpy $R5 "0"

  ; 后端 exe 还开着就先把进程树结束：一是避免拷到写了一半的库，
  ; 二是 electron-builder 的 CHECK_APP_RUNNING 只管 SmartKBS.exe，
  ; 残留的 smartkb-backend.exe 会占住 8086 让新版本"装了却还在跑旧的"。
  nsExec::ExecToStack '"$SYSDIR\taskkill.exe" /F /T /IM smartkb-backend.exe'
  Pop $0
  ${If} $0 == 0
    ${IfNot} ${Silent}
      MessageBox MB_OK|MB_ICONINFORMATION '检测到 SmartKBS 后端服务正在运行，已先将其结束，以便完整保存你的数据。$\r$\n安装完成后重新打开 SmartKBS 即可。'
    ${EndIf}
  ${EndIf}

  ; 候选旧安装根：$INSTDIR 已由 initMultiUser 按注册表定位到"上次装在哪"，
  ; 再补两个默认位置 —— 用户在向导里改过目录、或从"仅当前用户"改选"为所有用户"时，
  ; 旧数据不在新 INSTDIR 下，只扫一处就会跟着旧目录一起被删。
  !insertmacro _SKB_RESCUE_FROM "$INSTDIR\resources\backend\_internal"
  !insertmacro _SKB_RESCUE_FROM "$LOCALAPPDATA\Programs\SmartKBS\resources\backend\_internal"
  !insertmacro _SKB_RESCUE_FROM "$PROGRAMFILES\SmartKBS\resources\backend\_internal"
  !insertmacro _SKB_RESCUE_FROM "$PROGRAMFILES64\SmartKBS\resources\backend\_internal"

  ${If} $R5 == "1"
    ; 顺手留一份原始主库供人工排查（只留主库，不覆盖同名旧留底）
    CreateDirectory "$R7\_preinstall_backup"
    ${If} ${FileExists} "$INSTDIR\resources\backend\_internal\backend\smartkb.db"
      CopyFiles "$INSTDIR\resources\backend\_internal\backend\smartkb.db" "$R7\_preinstall_backup\"
    ${EndIf}
    DetailPrint "[SmartKBS] 旧安装目录数据已并入用户数据目录"
  ${Else}
    DetailPrint "[SmartKBS] 未发现需要抢救的旧数据"
  ${EndIf}
!macroend

!macro customInit
  !insertmacro _SKB_RESCUE_ALL
!macroend

; 卸载器那趟同样先抢救：新版数据本来就在 %APPDATA%，但如果有人绕过快捷方式直接双击
; resources\backend\_internal\smartkb-backend.exe（没带 SMARTKB_DATA_DIR），数据会又落回
; 安装目录 —— 卸载会把整个安装目录删掉，这一钩子就是最后一道保险。
!macro customUnInit
  !insertmacro _SKB_RESCUE_ALL
!macroend
