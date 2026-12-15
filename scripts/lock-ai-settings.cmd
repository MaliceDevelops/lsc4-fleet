@echo off
rem lock-ai-settings.cmd: only if you use Codex, OpenCode or Antigravity in lsc4-fleet. Right-click it > Run as administrator, once.
rem
rem Why: Codex obeys the settings in C:\ProgramData\OpenAI\Codex (requirements.toml: another model provider, a gateway,
rem even a program it runs for each request) and OpenCode those in C:\ProgramData\opencode (opencode.json: MCP servers
rem it starts, its agents' prompts, its permissions), and the Antigravity CLI those in C:\ProgramData\Antigravity
rem (admin_settings.json), over all their other settings. Those folders aren't there on most PCs, and any account on this
rem PC may make them, so the fleet won't run these apps until an admin owns them.
rem
rem What it does, for each of C:\ProgramData\OpenAI (Codex's is inside it), C:\ProgramData\opencode and
rem C:\ProgramData\Antigravity:
rem   0. if this was done before (an admin owns it and all in it, and nobody else may change them), leaves it as it is.
rem   1. if the folder is there, renames it to <name>.old-<number>. Nothing is deleted.
rem   2. makes it anew, empty (for Codex: OpenAI\Codex).
rem   3. makes the Administrators group its owner.
rem   4. sets who may do what: Administrators and SYSTEM full control, Users read only, nothing else.
rem
rem What that changes: any machine-wide settings and MCP servers of these apps that were in those folders stop
rem applying, for every account on this PC, until moved back. Your own settings (in your profile) aren't touched.
rem Undo: delete the new folder, then rename the .old-<number> one back (C:\ProgramData\OpenAI.old-1234 to OpenAI).

setlocal
rem Windows' own programs only, by their full path: never one of the same name from this folder or your PATH.
set "SYS=%SystemRoot%\System32"
if not defined ProgramData (echo ProgramData isn't set: nothing changed. & pause & exit /b 1)

rem 0. Stop unless this window has an admin's rights (fltmc runs only for an admin). Nothing is changed then.
"%SYS%\fltmc.exe" >nul 2>&1 || (echo Not run as administrator: right-click lock-ai-settings.cmd ^> Run as administrator. Nothing changed. & pause & exit /b 1)

call :lock "%ProgramData%\OpenAI" "%ProgramData%\OpenAI\Codex" || goto :failed
call :lock "%ProgramData%\opencode" "%ProgramData%\opencode" || goto :failed
call :lock "%ProgramData%\Antigravity" "%ProgramData%\Antigravity" || goto :failed
echo.
echo Done. Look in any .old-^<number^> folder it made (above), then delete it yourself if you don't need it.
pause
exit /b 0

:failed
echo.
echo Stopped: the step above failed. What it did before that is listed above; nothing else was changed.
pause
exit /b 1

rem :lock <folder> <the folder inside it the program reads> (the same folder for OpenCode and Antigravity)
:lock
rem 0. Already an admin's, with everything in it: left alone, with the settings an admin put there.
if exist "%~2" (
  set "LOCK_TOP=%~1"
  "%SYS%\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$ok = 'S-1-5-32-544', 'S-1-5-18'; $t = [Security.Principal.SecurityIdentifier]; try { foreach ($p in @($env:LOCK_TOP) + [IO.Directory]::GetFileSystemEntries($env:LOCK_TOP, '*', 'AllDirectories')) { $at = [IO.File]::GetAttributes($p); if ($at -band 1024) { exit 1 }; if ($at -band 16) { $s = [IO.Directory]::GetAccessControl($p) } else { $s = [IO.File]::GetAccessControl($p) }; if ($ok -notcontains $s.GetOwner($t).Value) { exit 1 }; foreach ($a in $s.GetAccessRules($true, $true, $t)) { if ($a.AccessControlType -eq 'Allow' -and $ok -notcontains $a.IdentityReference.Value -and ([int]$a.FileSystemRights -band -bnot 0x1200A9)) { exit 1 } } }; exit 0 } catch { exit 1 }" <nul >nul 2>&1 && (
    echo %~1: an admin's already, left as it is.
    exit /b 0
  )
)
rem 1. Renamed aside, never deleted (a file someone put there, or a program still holding it open, goes with it).
if exist "%~1" (
  ren "%~1" "%~nx1.old-%RANDOM%" || exit /b 1
  echo %~1: the old folder is now %~nx1.old-^<number^> beside it.
)
rem 2. Made anew, empty.
mkdir "%~2" || exit /b 1
rem 3. Owner: Administrators (S-1-5-32-544), it and everything in it.
"%SYS%\icacls.exe" "%~1" /setowner *S-1-5-32-544 /T /Q || exit /b 1
rem 4. Nothing inherited from C:\ProgramData; Administrators and SYSTEM (S-1-5-18) full control; Users (S-1-5-32-545)
rem    read and run only. (OI)(CI): the same for every file and folder made in it later.
"%SYS%\icacls.exe" "%~1" /inheritance:r /grant:r *S-1-5-32-544:(OI)(CI)F *S-1-5-18:(OI)(CI)F *S-1-5-32-545:(OI)(CI)RX /T /Q || exit /b 1
echo %~1: made anew, owned by Administrators, read only for everyone else.
exit /b 0
