# Build on the Windows release runner. Never compile or fetch code on the user's PC.
param([Parameter(Mandatory=$true)][string]$Destination)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$tag='b13368'
$work=Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $Destination,$work -Force | Out-Null
function Get-PinnedFile($url,$file,$hash) {
    Invoke-WebRequest -Uri $url -OutFile $file
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $hash) { throw "Checksum mismatch for $url" }
}
Get-PinnedFile "https://codeload.github.com/ggml-org/llama.cpp/tar.gz/refs/tags/$tag" "$work/src.tgz" '81e1232e7d10e175aeb1fcde4457c8f560475883c227639f18e7a7d995039f19'
Get-PinnedFile "https://github.com/ggml-org/llama.cpp/releases/download/$tag/llama-$tag-bin-win-vulkan-x64.zip" "$work/win.zip" '77549767d85ad0fa04d8c5823394baad7b24ee032e2f444b065c65d51e125a07'
tar -xzf "$work/src.tgz" -C $work
if ($LASTEXITCODE) { throw 'Source extraction failed' }
Expand-Archive "$work/win.zip" "$work/plugins"
$src="$work/llama.cpp-$tag"
Copy-Item "$PSScriptRoot/worker.cpp" "$src/tools/server"
Add-Content "$src/tools/server/CMakeLists.txt" ([Environment]::NewLine + (Get-Content "$PSScriptRoot/target.cmake" -Raw))
cmake -S $src -B "$work/build" -A x64 -DBUILD_SHARED_LIBS=ON -DGGML_BACKEND_DL=ON -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_SUBPROCESS=OFF
if ($LASTEXITCODE) { throw 'Native configure failed' }
cmake --build "$work/build" --config Release --target lfag-native --parallel 3
if ($LASTEXITCODE) { throw 'Native build failed' }
$bin="$work/build/bin/Release"
Copy-Item "$bin/lfag-native.exe","$bin/*.dll" $Destination
# The official matching build supplies CPU variants, OpenMP and Vulkan only.
# Do not ship the upstream network servers or the RPC plugin.
Copy-Item "$work/plugins/ggml-cpu-*.dll","$work/plugins/ggml-vulkan.dll","$work/plugins/libomp.dll","$work/plugins/LICENSE-LLVM-OpenMP" $Destination
Copy-Item "$src/LICENSE" "$Destination/LICENSE-llama.cpp"
Copy-Item "$src/vendor/cpp-httplib/LICENSE" "$Destination/LICENSE-cpp-httplib"
Copy-Item "$src/licenses/*" $Destination
