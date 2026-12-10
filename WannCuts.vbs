' Starts WannCuts without a terminal window. Double-click again to reopen the page.
' (The first time, the installer still opens in a window so you can follow it.)
Set sh = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
d = fs.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = d
If fs.FileExists(d & "\.venv\Scripts\pythonw.exe") Then
  sh.Run """" & d & "\.venv\Scripts\pythonw.exe"" """ & d & "\app.py""", 0, False
Else
  sh.Run """" & d & "\run.bat""", 1, False
End If
