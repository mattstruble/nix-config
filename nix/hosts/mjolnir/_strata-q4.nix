{
  lib,
  fetchFromGitHub,
  cmake,
  ninja,
  pkg-config,
  openssl,
  autoAddDriverRunpath,
  cudaPackages,
  python3,
  python3Packages,
}:
# Strata q4_lite engine (Niko1221/Strata) for Qwen4-35B-A3B, sm_75 (Titan RTX):
# the compiled engine plus the v0.2.29 production serve stack
# (terminal/serve - python -m serve.server) as one self-contained bundle.
#
# Unlike the flash-next bundle (_strata.nix) there is no setup.py staging: the
# server reads a plain config JSON (exe/args/cwd/tokenizer/model_name) and the
# pod entrypoint renders it — copies the git-owned ConfigMap file, injects the
# API key, execs python. The server is PID 1 (verified 124.1: SIGTERM drains,
# in-flight generations finish, VRAM frees).
#
# The engine builds the way docs/QWEN4_35B.md builds it, with STRATA_GGML_DIR
# dropped: a release build vendors no ggml (strata_ggml.cmake is the test
# oracle), and the ALL target pulls ggml-oracle parity tests that need the
# third_party/strata-ggml submodule — the build targets `strata` only.
# sm_75 is first-class for the release engine (built for 75;86;89;120, an
# fp32-FMA fallback below sm_80; STRATA_EXPERIMENTAL_SM60 is only for <75).
let
  pythonEnv = python3.withPackages (ps: with ps; [
    numpy
    jinja2
    regex
    pyyaml
    tqdm
    requests
    pillow
    psutil
    zstandard
  ]);
in
cudaPackages.backendStdenv.mkDerivation (finalAttrs: {
  pname = "strata-q4";
  version = "0.2.29";

  src = fetchFromGitHub {
    owner = "Niko1221";
    repo = "Strata";
    rev = "3f72fa282604d2405e00a73c928c5076bc0c0df0"; # pragma: allowlist secret (v0.2.29 git commit id)
    hash = "sha256-R6x4TS2vj+8aZYD5hf2Jh5QJ5G9BGKelgNyRwxhM6f0="; # pragma: allowlist secret
  };

  nativeBuildInputs = [
    cmake
    ninja
    pkg-config
    cudaPackages.cuda_nvcc
    autoAddDriverRunpath
  ];

  buildInputs = [
    cudaPackages.cccl
    cudaPackages.cuda_cudart
    cudaPackages.libcublas
    openssl
  ];

  # the engine, staged into a plain directory build (engine/ has its own
  # CMakeLists). fetchFromGitHub unpacks to source/, so the root is engine/
  # inside it.
  sourceRoot = "source/engine";

  cmakeFlags = [
    "-DSTRATA_ENABLE_CUDA=ON"
    "-DSTRATA_BUILD_TESTS=OFF"
    "-DSTRATA_NATIVE_EXPERTS=ON"
    "-DCMAKE_CUDA_ARCHITECTURES=75"
    "-DSTRATA_GEOMETRY=q4_lite"
  ];

  buildPhase = ''
    runHook preBuild
    cmake --build . --target strata -j $NIX_BUILD_CORES
    # -S is $src-relative: the vision project includes engine/cmake from the
    # repo root, so the unpacked tree cannot be relied on. CPU only
    # (STRATA_VISION_CUDA stays off): the endpoints run the reader resident
    # in RAM, so no VRAM competes with the KV.
    cmake -S "$src/terminal/tools/vision" -B build-vision -G Ninja \
      -DCMAKE_BUILD_TYPE=Release -DSTRATA_PORTABLE=OFF
    # The 0.2.25 own-tower reader, not the 0.1.59 binary: that one fails on
    # this model's qwen4 tokenizer, so it ships from the engine's own rev.
    cmake --build build-vision --target strata-vision -j $NIX_BUILD_CORES
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/bin
    install -m755 strata $out/bin/strata
    install -m755 build-vision/bin/strata-vision $out/bin/strata-vision
    # pythonEnv's interpreter is a nix-wrapped binary whose package
    # resolution (numpy/jinja2/regex/pyyaml/requests/psutil/zstandard) is
    # baked into the binary itself, so the bundle symlink is all the
    # PYTHONPATH the serve stack needs - verified against the live fleet's
    # imports and pods, not by env-var luck. If nixpkgs ever swaps the
    # wrapped binary for a script with ambient sys.path, the symlink alone
    # stops being enough and this line is where that shows up.
    ln -s ${pythonEnv}/bin/python3 $out/bin/python3
    # the serve stack: server.py, its dialect/kind/telemetry modules and the
    # strata_control package it imports, plus the tokenizer module the server
    # loads from the bundle root. Read-only in the bundle; the server only
    # ever reads them (verified: the pod's writes go to /dev/shm and the log).
    cp -r $src/terminal/serve $out/serve
    cp -r $src/terminal/strata_control $out/strata_control
    cp $src/terminal/tools/strata_tokenizer.py $out/strata_tokenizer.py
    rm -rf $out/serve/__pycache__ $out/strata_control/__pycache__
    chmod -R u+w $out/serve $out/strata_control

    cat > $out/bin/strata-q4-entrypoint <<'WRAPPER'
#!/bin/sh
set -e
BUNDLE="''${STRATA_BUNDLE:?STRATA_BUNDLE must point at the strata-q4 bundle}"
CONFIG_SRC="''${STRATA_Q4_CONFIG:?STRATA_Q4_CONFIG must name the mounted config JSON}"
# The server must NOT be started with a config whose api_key is empty (it
# would serve unauthenticated). The key lives in the litellm-keys Secret and
# reaches the process as API_KEY, so the entrypoint copies the read-only
# ConfigMap file into /dev/shm and writes the key in - the same shape the
# flash-next bundle used, minus the setup.py staging.
CONFIG_DIR=/dev/shm/strata-q4
CONFIG="$CONFIG_DIR/config.json"
mkdir -p "$CONFIG_DIR"
cp "$CONFIG_SRC" "$CONFIG"
if [ -n "''${API_KEY:-}" ]; then
  "$BUNDLE/bin/python3" - "$CONFIG" "$API_KEY" <<'KEYPY'
import json, sys
path, key = sys.argv[1], sys.argv[2]
with open(path) as f:
    cfg = json.load(f)
cfg["api_key"] = key
with open(path, "w") as f:
    json.dump(cfg, f, indent=1)
KEYPY
fi
# the server is PID 1: its SIGTERM handler drains (in-flight generations
# finish) and lifeline tears the engine down - verified, no STRATA_EXECV
# dance needed. PYTHONPATH puts serve/, strata_control/ and
# strata_tokenizer.py on the import path; the server spawns the engine with
# the config's own cwd, so the process cwd is irrelevant.
export PYTHONPATH="$BUNDLE"
export STRATA_REQUEST_LINES=1
exec "$BUNDLE/bin/python3" -m serve.server --engine strata \
  --config "$CONFIG" --host 0.0.0.0 --port "''${PORT:?PORT must name the listen port}"
WRAPPER
    chmod +x $out/bin/strata-q4-entrypoint
    runHook postInstall
  '';

  meta = {
    description = "Strata q4_lite engine + v0.2.29 serve stack: Qwen4-35B-A3B on sm_75";
    homepage = "https://github.com/Niko1221/Strata";
    license = lib.licenses.mit;
    mainProgram = "strata";
    platforms = [ "x86_64-linux" ];
  };
})
