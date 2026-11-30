Option Explicit

Dim fso, shell, baseDir, pythonExe, script, checkedLocations, answer
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
script = baseDir & "\app\kice_archive_gui.py"
checkedLocations = ""

If Not fso.FileExists(script) Then
  MsgBox "실행 파일을 찾을 수 없습니다:" & vbCrLf & script, vbCritical, "EBS 딸깍 다운로더 2.0"
  WScript.Quit 1
End If

pythonExe = ResolvePythonRuntime()
If pythonExe = "" Then
  answer = MsgBox( _
    "이 PC에 Python이 설치되어 있지 않습니다." & vbCrLf & vbCrLf & _
    "Python을 설치해야 프로그램을 실행할 수 있습니다." & vbCrLf & _
    "설치 시 반드시 하단의 'Add python.exe to PATH'를 체크해 주세요." & vbCrLf & vbCrLf & _
    "지금 Python 공식 다운로드 페이지(python.org)를 열까요?", _
    vbQuestion + vbYesNo, _
    "EBS 딸깍 다운로더 2.0 - Python 설치 필요" _
  )
  If answer = vbYes Then
    shell.Run "https://www.python.org/downloads/windows/", 1, False
  End If
  WScript.Quit 1
End If

If shell.Environment("PROCESS")("EBSI_LAUNCHER_DRY_RUN") = "1" Then
  WScript.Echo pythonExe
  WScript.Quit 0
End If

shell.CurrentDirectory = baseDir
shell.Run Quote(pythonExe) & " " & Quote(script), 1, False

Function ResolvePythonRuntime()
  Dim env, candidates, candidate, found
  Set env = shell.Environment("PROCESS")

  candidates = Array( _
    baseDir & "\.venv\Scripts\pythonw.exe", _
    baseDir & "\.venv\Scripts\python.exe", _
    env("LOCALAPPDATA") & "\Python\pythoncore-3.15-64\pythonw.exe", _
    env("LOCALAPPDATA") & "\Python\pythoncore-3.15-64\python.exe", _
    env("LOCALAPPDATA") & "\Python\bin\pythonw.exe", _
    env("LOCALAPPDATA") & "\Python\bin\python.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python315\pythonw.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python315\python.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python314\pythonw.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python314\python.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python313\pythonw.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python313\python.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python312\pythonw.exe", _
    env("LOCALAPPDATA") & "\Programs\Python\Python312\python.exe", _
    env("PROGRAMFILES") & "\Python315\pythonw.exe", _
    env("PROGRAMFILES") & "\Python315\python.exe", _
    env("PROGRAMFILES") & "\Python314\pythonw.exe", _
    env("PROGRAMFILES") & "\Python314\python.exe", _
    env("PROGRAMFILES") & "\Python313\pythonw.exe", _
    env("PROGRAMFILES") & "\Python313\python.exe", _
    env("PROGRAMFILES") & "\Python312\pythonw.exe", _
    env("PROGRAMFILES") & "\Python312\python.exe" _
  )

  For Each candidate In candidates
    found = ExistingFile(candidate)
    If found <> "" Then
      ResolvePythonRuntime = found
      Exit Function
    End If
  Next

  found = FindOnPath("pythonw.exe")
  If found <> "" Then
    ResolvePythonRuntime = found
    Exit Function
  End If

  ResolvePythonRuntime = FindOnPath("python.exe")
End Function

Function ExistingFile(path)
  If path <> "" Then
    checkedLocations = checkedLocations & "- " & path & vbCrLf
    If fso.FileExists(path) Then
      ExistingFile = path
      Exit Function
    End If
  End If
  ExistingFile = ""
End Function

Function FindOnPath(exeName)
  Dim exec, line
  checkedLocations = checkedLocations & "- PATH: " & exeName & vbCrLf
  On Error Resume Next
  Set exec = shell.Exec("%ComSpec% /c where " & exeName & " 2>nul")
  If Err.Number <> 0 Then
    Err.Clear
    FindOnPath = ""
    Exit Function
  End If
  On Error GoTo 0
  If Not exec.StdOut.AtEndOfStream Then
    line = Trim(exec.StdOut.ReadLine)
    If fso.FileExists(line) Then
      FindOnPath = line
      Exit Function
    End If
  End If
  FindOnPath = ""
End Function

Function Quote(value)
  Quote = Chr(34) & value & Chr(34)
End Function
