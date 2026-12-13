[Setup]
; Fixed install identity.  All shipped releases (v<=2.6.x) derived their
; AppId from the old AppName "text2image_pro"; the product now renames
; to "2image", so the AppId is pinned to that legacy value to keep every
; past and future installer treating this as ONE application — a new
; version upgrades the existing install in place (same directory, same
; uninstaller) instead of creating a parallel instance.
; NEVER change this value and NEVER embed the version number in it.
AppId=text2image_pro
AppName={APP_NAME}
AppVersion={APP_VERSION}
AppVerName={APP_NAME} v{APP_VERSION}
DefaultDirName={localappdata}\{APP_NAME}
DefaultGroupName={APP_NAME}
PrivilegesRequired=lowest
SetupIconFile={ICON_PATH}
UninstallDisplayIcon={app}\{APP_EXE_NAME}.exe
OutputDir="{OUTPUT_DIR}"
OutputBaseFilename={OUTPUT_BASE}
Compression=lzma
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Pick the wizard language from the Windows UI language (Chinese Simplified or
; English); the language selector only appears when neither of them matches.
ShowLanguageDialog=auto

[Languages]
; Inno Setup 6 ships without Simplified Chinese (it became an official language
; in 7.x), so the translation is bundled with the repository, see
; installer/languages/README.md.  English always comes from the compiler.
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinesesimp"; MessagesFile: "{LANGUAGES_DIR}\ChineseSimplified.isl"

[CustomMessages]
english.AdditionalIcons=Additional icons:
chinesesimp.AdditionalIcons=附加快捷方式：
english.CreateDesktopIcon=Create a &desktop icon
chinesesimp.CreateDesktopIcon=创建桌面快捷方式(&D)
english.LaunchProgram=Launch %1
chinesesimp.LaunchProgram=运行 %1

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{SRC_DIR}\{APP_EXE_NAME}.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{SRC_DIR}\2image_updater.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{ICON_PATH}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{APP_NAME}"; Filename: "{app}\{APP_EXE_NAME}.exe"; IconFilename: "{app}\{ICON_BASENAME}"
Name: "{userdesktop}\{APP_NAME}"; Filename: "{app}\{APP_EXE_NAME}.exe"; IconFilename: "{app}\{ICON_BASENAME}"; Tasks: desktopicon

[Run]
Filename: "{app}\{APP_EXE_NAME}.exe"; Description: "{cm:LaunchProgram,{APP_NAME}}"; Flags: nowait postinstall skipifsilent
