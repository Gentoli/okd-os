set default-script
set script-interpreter := ["bash", "-euo", "pipefail"]
set no-cd

[env("KOTLIN_MAIN_KTS_COMPILED_SCRIPTS_CACHE_DIR", "")]
run $RENDER_DIR=(if env("RENDER_DIR", "") == "" { invocation_directory() / "out" } else { env("RENDER_DIR") }):
    mkdir -p "$RENDER_DIR/.github/workflows"
    file="$RENDER_DIR/.github/workflows/build.yaml"
    kotlinr pipeline/build.main.kts "$TARGET"
    first=$(sha256sum "$file")
    kotlinr pipeline/build.main.kts "$TARGET"
    echo "$first" | sha256sum -c -
    actionlint "$file"
