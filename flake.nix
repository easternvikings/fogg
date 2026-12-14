{
  description = "Fogg — offline voice dictation and AI voice commands for Hyprland";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs =
    { self, nixpkgs }:
    let
      lib = nixpkgs.lib;
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = f: lib.genAttrs systems (system: f system nixpkgs.legacyPackages.${system});
    in
    {
      overlays.default = final: _prev: {
        fogg = final.callPackage ./nix/package.nix { };
      };

      packages = forAllSystems (
        _system: pkgs:
        let
          fogg = pkgs.callPackage ./nix/package.nix { };
        in
        {
          inherit fogg;
          default = fogg;
        }
      );

      apps = forAllSystems (
        system: _pkgs: {
          default = {
            type = "app";
            program = lib.getExe self.packages.${system}.fogg;
            meta = self.packages.${system}.fogg.meta;
          };
        }
      );

      homeManagerModules = rec {
        fogg = import ./nix/hm-module.nix self;
        default = fogg;
      };

      nixosModules = rec {
        fogg = import ./nix/nixos-module.nix self;
        default = fogg;
      };

      devShells = forAllSystems (
        system: pkgs: {
          default = pkgs.mkShell {
            packages = [
              self.packages.${system}.fogg.passthru.foggPython
              pkgs.uv
              pkgs.wtype
              pkgs.wl-clipboard
              pkgs.grim
              pkgs.pipewire
              pkgs.wireplumber
              pkgs.pulseaudio
              pkgs.playerctl
              pkgs.quickshell
            ]
            ++ lib.optional (self.packages.${system}.fogg.passthru.sttPythonEnv != null)
              self.packages.${system}.fogg.passthru.sttPythonEnv;
          };
        }
      );

      checks = forAllSystems (
        system: pkgs:
        let
          fogg = self.packages.${system}.fogg;

          nixosEval = lib.nixosSystem {
            inherit system;
            modules = [
              self.nixosModules.default
              {
                programs.fogg = {
                  enable = true;
                  enableUserUnits = true;
                };
                fileSystems."/" = {
                  device = "none";
                  fsType = "ext4";
                };
                boot.loader.grub.enable = false;
                system.stateVersion = "25.05";
              }
            ];
          };

          hmLib = lib.extend (_: _: { hm.dag.entryAfter = _deps: data: data; });

          evalHm =
            hyprConfigType:
            (hmLib.evalModules {
              specialArgs = {
                inherit pkgs;
              };
              modules = [
                self.homeManagerModules.default
                {
                  options = {
                    home.packages = hmLib.mkOption {
                      type = hmLib.types.listOf hmLib.types.package;
                      default = [ ];
                    };
                    home.activation = hmLib.mkOption {
                      type = hmLib.types.attrsOf hmLib.types.anything;
                      default = { };
                    };
                    xdg.configHome = hmLib.mkOption {
                      type = hmLib.types.str;
                      default = "/home/test/.config";
                    };
                    xdg.configFile = hmLib.mkOption {
                      type = hmLib.types.attrsOf hmLib.types.anything;
                      default = { };
                    };
                    systemd.user.services = hmLib.mkOption {
                      type = hmLib.types.attrsOf hmLib.types.anything;
                      default = { };
                    };
                    wayland.windowManager.hyprland = {
                      enable = hmLib.mkOption {
                        type = hmLib.types.bool;
                        default = true;
                      };
                      extraConfig = hmLib.mkOption {
                        type = hmLib.types.lines;
                        default = "";
                      };
                    }
                    // lib.optionalAttrs (hyprConfigType != null) {
                      configType = hmLib.mkOption {
                        type = hmLib.types.enum [
                          "lua"
                          "hyprlang"
                        ];
                        default = hyprConfigType;
                      };
                    };
                  };
                  config.services.fogg = {
                    enable = true;
                    hyprland.enable = true;
                    pipewireEchoCancel.enable = true;
                    settings.overlay.theme = "classic";
                  };
                }
              ];
            }).config;

          hmLua = evalHm "lua";
          hmConf = evalHm "hyprlang";
          hmLegacy = evalHm null;
        in
        {
          package = fogg;

          smoke = pkgs.runCommand "fogg-smoke-check" { } ''
            export HOME="$(mktemp -d)"
            export XDG_CONFIG_HOME="$HOME/.config"
            export XDG_STATE_HOME="$HOME/.local/state"
            export XDG_DATA_HOME="$HOME/.local/share"
            export XDG_RUNTIME_DIR="$HOME/run"
            mkdir -p "$XDG_RUNTIME_DIR"
            chmod 700 "$XDG_RUNTIME_DIR"

            # Verify CLI entrypoints work out of the read-only Nix store
            "${lib.getExe fogg}" help >/dev/null
            "${lib.getExe fogg}" status --json >/dev/null
            "${lib.getExe fogg}" config path >/dev/null

            # Verify pre-provisioned sherpa-onnx + numpy runtime
            ${lib.optionalString (fogg.passthru.sttPythonEnv != null) ''
              "${fogg.passthru.sttPythonEnv}/bin/python3" -c "
              import numpy, sherpa_onnx
              assert hasattr(sherpa_onnx, 'OnlineRecognizer')
              assert hasattr(sherpa_onnx, 'OnlinePunctuation')
              assert hasattr(sherpa_onnx, 'OfflineRecognizer')
              print('sherpa-onnx OK:', sherpa_onnx.__file__)
              "
            ''}

            # Verify wrapped runtime binaries, env vars & GTK4/Libadwaita/librsvg GI typelibs
            # directly inside the compiled binary wrapper's live Python process.
            probe_dir="$(mktemp -d)"
            cat > "$probe_dir/sitecustomize.py" <<'PY'
            import os, shutil, cairo, gi
            for ns, ver in (
                ("GLib", "2.0"),
                ("Gio", "2.0"),
                ("Gdk", "4.0"),
                ("Gtk", "4.0"),
                ("Adw", "1"),
                ("Pango", "1.0"),
                ("Rsvg", "2.0"),
            ):
                gi.require_version(ns, ver)
            from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, Rsvg  # noqa: F401
            for bin_name in (
                "wtype", "wl-copy", "wl-paste", "grim", "pw-play", "wpctl",
                "parec", "pactl", "playerctl", "notify-send", "xdg-open",
                "uv", "quickshell", "qs",
            ):
                assert shutil.which(bin_name), f"missing runtime binary: {bin_name}"
            assert os.path.isfile(os.environ["FOGG_BIN"]), "FOGG_BIN missing"
            assert os.path.isfile(os.environ["FOGG_QUICKSHELL_BIN"]), "FOGG_QUICKSHELL_BIN missing"
            assert os.path.isfile(os.environ["FOGG_STT_TRANSDUCER_PYTHON"]), "FOGG_STT_TRANSDUCER_PYTHON missing"
            with open(os.environ["FOGG_PROBE_OK"], "w", encoding="utf-8") as fh:
                fh.write("ok\n")
            PY
            FOGG_PROBE_OK="$probe_dir/ok" PYTHONPATH="$probe_dir" "${lib.getExe fogg}" help >/dev/null
            test -f "$probe_dir/ok"

            # Verify desktop entries & icons
            test -f "${fogg}/share/applications/fogg-settings.desktop"
            test -f "${fogg}/share/applications/fogg-tutorial.desktop"
            test -f "${fogg}/share/icons/hicolor/scalable/apps/fogg-symbolic.svg"

            # Verify NixOS & Home Manager modules evaluate cleanly without realizing a full OS closure
            ${lib.optionalString (
              !(builtins.elem fogg nixosEval.config.environment.systemPackages
                && nixosEval.config.programs.nix-ld.enable
                && nixosEval.config.systemd.user.services ? fogg-overlay
                && nixosEval.config.systemd.user.services ? fogg-tray)
            ) ''echo "NixOS module assertion failed" >&2; exit 1''}
            grep -Fq 'fogg overlay' <<< ${lib.escapeShellArg nixosEval.config.systemd.user.services.fogg-overlay.serviceConfig.ExecStart}
            grep -Fq 'hl.bind("ALT + Alt_R"' <<< ${lib.escapeShellArg hmLua.xdg.configFile."hypr/fogg.lua".text}
            grep -Fq 'release = true, transparent = true, non_consuming = true' <<< ${lib.escapeShellArg hmLua.xdg.configFile."hypr/fogg.lua".text}
            grep -Fq 'non_consuming = true, release = true, transparent = true' <<< ${lib.escapeShellArg hmLua.xdg.configFile."hypr/fogg.lua".text}
            grep -Fq 'require("fogg")' <<< ${lib.escapeShellArg hmLua.wayland.windowManager.hyprland.extraConfig}
            grep -Fq 'bindi  = ALT, Alt_R' <<< ${lib.escapeShellArg hmConf.xdg.configFile."hypr/fogg.conf".text}
            grep -Fq 'source = /home/test/.config/hypr/fogg.conf' <<< ${lib.escapeShellArg hmConf.wayland.windowManager.hyprland.extraConfig}
            grep -Fq 'bindi  = ALT, Alt_R' <<< ${lib.escapeShellArg hmLegacy.xdg.configFile."hypr/fogg.conf".text}
            grep -Fq 'source = /home/test/.config/hypr/fogg.conf' <<< ${lib.escapeShellArg hmLegacy.wayland.windowManager.hyprland.extraConfig}

            touch "$out"
          '';
        }
      );
    };
}
