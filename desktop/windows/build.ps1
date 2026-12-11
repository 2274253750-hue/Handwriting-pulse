param(
    [string]$Python = 'python',
    [string]$MakeNSIS = 'makensis',
    [string]$BuildRoot = "$PSScriptRoot/../../../.inkpulse-build/desktop",
    [string]$OutputDir = "$PSScriptRoot/../../../交付",
    [ValidatePattern('^\d{1,4}\.\d{1,4}\.\d{1,4}$')]
    [string]$DesktopVersion,
    [ValidatePattern('^\d{1,4}\.\d{1,4}\.\d{1,4}$')]
    [string]$CandidateVersion
)
$ErrorActionPreference = 'Stop'
if ($DesktopVersion -and $CandidateVersion) {
    throw '桌面正式版与实验版请选择一个版本号。'
}
$sourceRoot = (Resolve-Path "$PSScriptRoot/..").Path
$faceModel = Join-Path $sourceRoot 'vendor/yunet/face_detection_yunet_2023mar.onnx'
if ((Get-FileHash -LiteralPath $faceModel -Algorithm SHA256).Hash -ne '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4') {
    throw '人脸检测模型与 OpenCV 官方文件校验值不一致。'
}
$BuildRoot = [IO.Path]::GetFullPath($BuildRoot)
$OutputDir = [IO.Path]::GetFullPath($OutputDir)
[void][IO.Directory]::CreateDirectory($BuildRoot)
[void][IO.Directory]::CreateDirectory($OutputDir)
$bootstrap = Join-Path $BuildRoot 'MicrosoftEdgeWebview2Setup.exe'
if (-not (Test-Path -LiteralPath $bootstrap)) {
    Invoke-WebRequest 'https://go.microsoft.com/fwlink/p/?LinkId=2124703' -OutFile $bootstrap
}
$signature = Get-AuthenticodeSignature -LiteralPath $bootstrap
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation,') {
    throw '无法确认 WebView2 引导程序的微软签名。'
}

$env:PYINSTALLER_CONFIG_DIR = Join-Path $BuildRoot 'pyinstaller-cache'
$payloadRoot = Join-Path $BuildRoot 'dist'
$pythonLicense = & $Python -c "import sys; from pathlib import Path; print(Path(sys.base_prefix) / 'LICENSE.txt')"
$candidateAssets = @()
if ($CandidateVersion) {
    $marker = Join-Path $BuildRoot 'expression-candidate.txt'
    [IO.File]::WriteAllText($marker, $CandidateVersion)
    $candidateAssets = @('--add-data', "${marker}:.")
}
& $Python -m PyInstaller --clean --noconfirm --windowed --onedir --name InkPulseTeacher `
    --workpath "$BuildRoot/work" --distpath $payloadRoot --specpath $BuildRoot `
    --paths "$sourceRoot/vendor/distilly/tools" --add-data "${sourceRoot}/vendor/distilly:vendor/distilly" `
    --add-data "${sourceRoot}/vendor/yunet:vendor/yunet" --copy-metadata opencv-python-headless --copy-metadata numpy `
    --add-data "${sourceRoot}/platform-tools:platform-tools" --add-data "${sourceRoot}/web:web" `
    --add-data "${sourceRoot}/learning_bench/评分卡.txt:learning_bench" `
    --recursive-copy-metadata pywebview --copy-metadata pyinstaller --copy-metadata pillow --add-data "${pythonLicense}:licenses/python" `
    --add-data "${sourceRoot}/../LICENSE:." @candidateAssets "$sourceRoot/desktop_app.py"
if ($LASTEXITCODE -ne 0) { throw '生成教师端可执行程序失败。' }

$payload = Join-Path $payloadRoot 'InkPulseTeacher'
$prefix = $payload.Length + 1
$manifest = Join-Path $BuildRoot 'uninstall-files.nsh'
$items = Get-ChildItem -LiteralPath $payload -Recurse
$lines = @($items | Where-Object { -not $_.PSIsContainer } | ForEach-Object {
    'Delete "$INSTDIR\' + $_.FullName.Substring($prefix).Replace('$','$$') + '"'
}) + @($items | Where-Object { $_.PSIsContainer } | Sort-Object { $_.FullName.Length } -Descending | ForEach-Object {
    'RMDir "$INSTDIR\' + $_.FullName.Substring($prefix).Replace('$','$$') + '"'
})
[IO.File]::WriteAllLines($manifest, [string[]]$lines, [Text.UTF8Encoding]::new($true))
$version = $DesktopVersion
if (-not $version) {
    $version = (Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $sourceRoot '../app.json') | ConvertFrom-Json).expo.version
}
$product = '笔迹脉搏教师端'
$candidateDefines = @()
if ($CandidateVersion) {
    $version = $CandidateVersion
    $product += '-表情实验'
    $candidateDefines = @('/DEXPRESSION_CANDIDATE')
}
$output = Join-Path $OutputDir "$product-$version-Windows-x64-安装.exe"
& $MakeNSIS '/INPUTCHARSET' 'UTF8' '/V2' "/DVERSION=$version" "/DOUTPUT=$output" "/DPAYLOAD=$payload" `
    "/DUNINSTALL_FILES=$manifest" "/DWEBVIEW_SETUP=$bootstrap" @candidateDefines "$PSScriptRoot/teacher.nsi"
if ($LASTEXITCODE -ne 0) { throw '生成 Windows 安装包失败。' }
Get-Item -LiteralPath $output | Select-Object FullName, Length
