{
  lib,
  stdenv,
  makeWrapper,
  wrapGAppsHook4,
  gobject-introspection,
  python3,
  python3Packages,
  gtk4,
  libadwaita,
  librsvg,
  adwaita-icon-theme,
  hicolor-icon-theme,
  wtype,
  wl-clipboard,
  grim,
  pipewire,
  wireplumber,
  pulseaudio,
  playerctl,
  libnotify,
  xdg-utils,
  uv,
  quickshell ? null,
  whisper-cpp ? null,
  withGui ? true,
  withOverlay ? quickshell != null,
  withSherpaOnnx ? python3Packages ? sherpa-onnx,
  withFasterWhisper ? false,
  withWhisperCpp ? false,
}:

let
  manifest = builtins.fromJSON (builtins.readFile ../manifest.json);
  version = manifest.version;

  foggPython = python3.withPackages (
    ps:
    lib.optionals withGui [
      ps.pygobject3
      ps.pycairo
    ]
  );

  hasSherpaOnnx = withSherpaOnnx && (python3Packages ? sherpa-onnx);
  hasFasterWhisper = withFasterWhisper && (python3Packages ? faster-whisper);

  sttPythonEnv =
    if hasSherpaOnnx || hasFasterWhisper then
      python3.withPackages (
        ps:
        [ ps.numpy ]
        ++ lib.optional hasSherpaOnnx ps.sherpa-onnx
        ++ lib.optional hasFasterWhisper ps.faster-whisper
      )
    else
      null;

  runtimeDeps = [
    foggPython
    wtype
    wl-clipboard
    grim
    pipewire
    wireplumber
    pulseaudio
    playerctl
    libnotify
    xdg-utils
    uv
  ]
  ++ lib.optional (withOverlay && quickshell != null) quickshell
  ++ lib.optional (withWhisperCpp && whisper-cpp != null) whisper-cpp;

  rootDir = toString ../.;

  src = lib.cleanSourceWith {
    src = ../.;
    filter =
      path: _type:
      let
        rel = lib.removePrefix (rootDir + "/") (toString path);
        top = builtins.head (lib.splitString "/" rel);
        base = baseNameOf path;
      in
      !(base == "__pycache__" || lib.hasSuffix ".pyc" base || lib.hasSuffix ".pyo" base)
      && (
        builtins.elem top [
          "fogg"
          "providers.py"
          "config.toml"
          "manifest.json"
          "releases.json"
          "BarWidget.qml"
          "Service.qml"
          "LICENSE"
          "fogg_core"
          "ui"
          "overlay"
          "voice"
          "pipewire"
          "assets"
        ]
        || lib.hasPrefix "ui-" top
      );
  };
in
stdenv.mkDerivation {
  pname = "fogg";
  inherit version src;

  nativeBuildInputs = [
    makeWrapper
  ]
  ++ lib.optionals withGui [
    wrapGAppsHook4
    gobject-introspection
  ];

  buildInputs = [
    foggPython
  ]
  ++ lib.optionals withGui [
    gtk4
    libadwaita
    librsvg
    adwaita-icon-theme
    hicolor-icon-theme
  ];

  # We invoke makeWrapper once in postFixup with gappsWrapperArgs to avoid double-wrapping.
  dontWrapGApps = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall

    dest="$out/lib/fogg"
    install -dm755 "$dest" \
      "$out/bin" \
      "$out/share/applications" \
      "$out/share/icons/hicolor/scalable/apps" \
      "$out/share/licenses/fogg"

    install -Dm755 fogg "$dest/fogg"
    install -Dm644 providers.py "$dest/providers.py"
    install -Dm644 config.toml "$dest/config.toml"
    install -Dm644 manifest.json "$dest/manifest.json"
    [ -f releases.json ] && install -Dm644 releases.json "$dest/releases.json"
    install -Dm644 BarWidget.qml "$dest/BarWidget.qml"
    install -Dm644 Service.qml "$dest/Service.qml"
    printf '%s\n' "${version}" > "$dest/VERSION"
    chmod 644 "$dest/VERSION"

    for dir in fogg_core ui overlay voice pipewire assets; do
      [ -d "$dir" ] || continue
      while IFS= read -r -d "" f; do
        mode=644
        [ -x "$f" ] && mode=755
        install -Dm"$mode" "$f" "$dest/$f"
      done < <(find "$dir" -type f -print0)
    done

    for dir in ui-*; do
      [ -d "$dir" ] || continue
      while IFS= read -r -d "" f; do
        install -Dm644 "$f" "$dest/$f"
      done < <(find "$dir" -type f -print0)
    done

    cat > "$out/share/applications/fogg-settings.desktop" <<EOF
    [Desktop Entry]
    Type=Application
    Name=Fogg Settings
    GenericName=Voice Layer Settings
    Comment=Configure Fogg voice, streaming STT, custom vocabulary, and safety
    Exec=$out/bin/fogg settings
    Icon=fogg-symbolic
    StartupWMClass=dev.fogg.Settings
    Categories=Settings;AudioVideo;
    Terminal=false
    EOF

    cat > "$out/share/applications/fogg-tutorial.desktop" <<EOF
    [Desktop Entry]
    Type=Application
    Name=Fogg Tutorial
    GenericName=Voice Layer Quickstart
    Comment=Interactive quickstart guide for Fogg
    Exec=$out/bin/fogg tutorial
    Icon=fogg-symbolic
    StartupWMClass=dev.fogg.Setup
    Categories=Settings;AudioVideo;
    Terminal=false
    EOF

    for icon in assets/icons/fogg*-symbolic.svg; do
      [ -f "$icon" ] && install -Dm644 "$icon" "$out/share/icons/hicolor/scalable/apps/$(basename "$icon")"
    done

    [ -f LICENSE ] && install -Dm644 LICENSE "$out/share/licenses/fogg/LICENSE"

    runHook postInstall
  '';

  postFixup = ''
    # Precompile bytecode after patchShebangs with unchecked-hash invalidation so
    # immutable /nix/store mtime normalization (mtime=1) still gets instant .pyc hits.
    "${foggPython}/bin/python3" -m compileall -q -f \
      --invalidation-mode=unchecked-hash \
      -d "$out/lib/fogg" \
      "$out/lib/fogg/fogg_core" \
      "$out/lib/fogg/ui" \
      "$out/lib/fogg/voice" \
      "$out/lib/fogg/providers.py"

    wrapperArgs=(
      --add-flags "$out/lib/fogg/fogg"
      --suffix PATH : "${lib.makeBinPath runtimeDeps}"
      --set-default FOGG_BIN "$out/bin/fogg"
    )
    ${lib.optionalString hasSherpaOnnx ''
      wrapperArgs+=(--set-default FOGG_STT_TRANSDUCER_PYTHON "${sttPythonEnv}/bin/python3")
    ''}
    ${lib.optionalString hasFasterWhisper ''
      wrapperArgs+=(--set-default FOGG_STT_PYTHON "${sttPythonEnv}/bin/python3")
    ''}
    ${lib.optionalString (withOverlay && quickshell != null) ''
      wrapperArgs+=(--set-default FOGG_QUICKSHELL_BIN "${lib.getExe quickshell}")
    ''}
    ${lib.optionalString withGui ''
      wrapperArgs+=("''${gappsWrapperArgs[@]}")
    ''}

    makeWrapper "${foggPython}/bin/python3" "$out/bin/fogg" "''${wrapperArgs[@]}"
  '';

  passthru = {
    inherit foggPython sttPythonEnv runtimeDeps;
  };

  meta = {
    description = "Offline voice dictation and AI voice commands for Hyprland";
    homepage = manifest.homepage or "https://github.com/easternvikings/fogg";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "fogg";
  };
}
