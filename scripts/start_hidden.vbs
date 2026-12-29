Set fso = CreateObject("Scripting.FileSystemObject")
ScriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
ProjectDir = fso.GetParentFolderName(ScriptDir)

Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = ProjectDir
WshShell.Run """" & ProjectDir & "\.venv\Scripts\pythonw.exe"" -m backend.app", 0, False
