# 처음부터 다시 빌드해 dist\개인정보보호도우미.exe 를 만든다.
# 사용법: pwsh -File build\build.ps1   (Windows PowerShell 5.1 도 가능)
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$name = '개인정보보호도우미.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "가상환경 파이썬이 없습니다: $python" }

# 작업 폴더와 1차 산출물은 임시 폴더에 둔다(이번 실행 전용, 끝나면 삭제).
$temp = Join-Path ([IO.Path]::GetTempPath()) ("piiguard-build-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$work = Join-Path $temp 'work'
$out = Join-Path $temp 'dist'
$dist = Join-Path $root 'dist'

$watch = [Diagnostics.Stopwatch]::StartNew()
Remove-Item Env:PYTHONPATH, Env:PYTHONHOME -ErrorAction SilentlyContinue
# PyInstaller 는 진행 로그를 stderr 로 쓴다. 성공 여부는 종료 코드로 판단한다.
$ErrorActionPreference = 'Continue'
& $python -m PyInstaller --noconfirm --clean --workpath $work --distpath $out (Join-Path $PSScriptRoot 'pii_guard.spec')
$code = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($code -ne 0) { throw "PyInstaller 실패 (종료 코드 $code). 작업 폴더: $temp" }

New-Item -ItemType Directory -Force -Path $dist | Out-Null
Copy-Item -LiteralPath (Join-Path $out $name) -Destination (Join-Path $dist $name) -Force
Remove-Item -LiteralPath $temp -Recurse -Force

$exe = Get-Item -LiteralPath (Join-Path $dist $name)
Write-Host ("완료: {0}  {1:N1} MB  ({2:N0}초)" -f $exe.FullName, ($exe.Length / 1MB), $watch.Elapsed.TotalSeconds)
$extra = Get-ChildItem -LiteralPath $dist -Force | Where-Object Name -ne $name
if ($extra) { Write-Warning ("dist 에 exe 말고 다른 파일이 있습니다: " + ($extra.Name -join ', ')) }
