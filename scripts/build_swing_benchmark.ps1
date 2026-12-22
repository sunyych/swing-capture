[CmdletBinding()]
param(
    [string]$NdkRoot = "D:\Android\Sdk\ndk\28.2.13676358"
)

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$target = "aarch64-linux-android"
$toolchain = Join-Path $NdkRoot "toolchains\llvm\prebuilt\windows-x86_64\bin"
$linker = Join-Path $toolchain "clang.exe"
if (!(Test-Path -LiteralPath $linker -PathType Leaf)) {
    throw "NDK clang not found at $linker. Supply -NdkRoot with the path to an installed NDK."
}

$buildDir = Join-Path $repo "native\swing_bench\target"
$manifest = Join-Path $repo "native\swing_bench\Cargo.toml"
$destination = Join-Path $repo "artifacts\comparison"
cargo --config "target.$target.linker='$linker'" --config "target.$target.rustflags=['-C','link-arg=--target=aarch64-linux-android29']" build --locked --release --target $target --target-dir $buildDir --bins --manifest-path $manifest
if ($LASTEXITCODE -ne 0) {
    throw "Android ARM64 benchmark build failed with exit code $LASTEXITCODE."
}

New-Item -ItemType Directory -Force -Path $destination | Out-Null
foreach ($binary in @("bench_swing_gpu", "bench_swing_resize", "bench_swing_pipeline", "bench_swing_rolling")) {
    Copy-Item -LiteralPath (Join-Path $buildDir "$target\release\$binary") -Destination $destination
}
