Set WshShell = CreateObject("WScript.Shell")
here = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
pyw = here & "\..\.conda\pythonw.exe"
If Not CreateObject("Scripting.FileSystemObject").FileExists(pyw) Then pyw = "pythonw.exe"
WshShell.CurrentDirectory = here
WshShell.Run """" & pyw & """ """ & here & "\view_screen_ios.py""", 0, False
