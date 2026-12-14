self:
{
  config,
  lib,
  pkgs,
  options,
  ...
}:

let
  cfg = config.services.fogg;
  tomlFormat = pkgs.formats.toml { };
  defaultPackage = self.packages.${pkgs.stdenv.hostPlatform.system}.fogg;
  foggBin = lib.getExe cfg.package;

  defaultConfigData = builtins.fromTOML (builtins.readFile ../config.toml);

  renderedConfig =
    if cfg.settings == { } then
      "${cfg.package}/lib/fogg/config.toml"
    else
      tomlFormat.generate "fogg-config.toml" (lib.recursiveUpdate defaultConfigData cfg.settings);

  hasHmHyprland =
    options ? wayland
    && options.wayland ? windowManager
    && options.wayland.windowManager ? hyprland;

  hasHmHyprlandConfigType =
    hasHmHyprland && (options.wayland.windowManager.hyprland ? configType);

  effectiveHyprlandConfigType =
    if cfg.hyprland.configType != "auto" then
      cfg.hyprland.configType
    else if hasHmHyprlandConfigType then
      config.wayland.windowManager.hyprland.configType
    else if hasHmHyprland then
      "hyprlang"
    else if (pkgs ? hyprland && lib.versionAtLeast (pkgs.hyprland.version or "0") "0.57.0") then
      "lua"
    else
      "hyprlang";

  luaKeySpec =
    mod: key: if mod == "" then key else "${mod} + ${key}";

  hyprlandLua = ''
    -- >>> fogg
    -- Fogg voice layer (managed by Home Manager: services.fogg.hyprland)
    local fogg = ${builtins.toJSON foggBin}
    hl.bind(${builtins.toJSON (luaKeySpec cfg.hyprland.talkMod cfg.hyprland.talkKey)}, hl.dsp.exec_cmd(fogg .. " down"), { ignore_mods = true, description = "Fogg: talk key" })
    hl.bind(${builtins.toJSON (luaKeySpec cfg.hyprland.talkMod cfg.hyprland.talkKey)}, hl.dsp.exec_cmd(fogg .. " up"), { ignore_mods = true, release = true, transparent = true, non_consuming = true, description = "Fogg: talk key released" })
    hl.bind(${builtins.toJSON (luaKeySpec cfg.hyprland.dictateMod cfg.hyprland.dictateKey)}, hl.dsp.exec_cmd(fogg .. " dictate down"), { ignore_mods = true, non_consuming = true, description = "Fogg: dictation" })
    hl.bind(${builtins.toJSON (luaKeySpec cfg.hyprland.dictateMod cfg.hyprland.dictateKey)}, hl.dsp.exec_cmd(fogg .. " dictate up"), { ignore_mods = true, non_consuming = true, release = true, transparent = true, description = "Fogg: dictation released" })
    -- <<< fogg
  '';

  hyprlandConf = ''
    # >>> fogg
    # Fogg voice layer (managed by Home Manager: services.fogg.hyprland)
    bindi  = ${cfg.hyprland.talkMod}, ${cfg.hyprland.talkKey}, exec, ${foggBin} down
    bindri = ${cfg.hyprland.talkMod}, ${cfg.hyprland.talkKey}, exec, ${foggBin} up
    bindni = ${cfg.hyprland.dictateMod}, ${cfg.hyprland.dictateKey}, exec, ${foggBin} dictate down
    bindrni = ${cfg.hyprland.dictateMod}, ${cfg.hyprland.dictateKey}, exec, ${foggBin} dictate up
    # <<< fogg
  '';
in
{
  options.services.fogg = {
    enable = lib.mkEnableOption "Fogg offline voice dictation and Hyprland voice commands";

    package = lib.mkOption {
      type = lib.types.package;
      default = defaultPackage;
      defaultText = lib.literalExpression "inputs.fogg.packages.\${pkgs.stdenv.hostPlatform.system}.fogg";
      description = "The Fogg package to install.";
    };

    overlay = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable the standalone Quickshell spark overlay (`fogg-overlay.service`).";
      };
    };

    tray = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable the StatusNotifierItem tray icon (`fogg-tray.service`).";
      };
    };

    wake = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Enable the hands-free wake word listener (`fogg-listen.service`).";
      };
    };

    pipewireEchoCancel = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = "Install Fogg's PipeWire WebRTC echo-cancellation drop-in.";
      };
    };

    hyprland = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = false;
        description = ''
          Write Hyprland keybindings to `~/.config/hypr/fogg.lua` (Hyprland 0.57+)
          or `~/.config/hypr/fogg.conf` (legacy Hyprlang). When Home Manager's
          `wayland.windowManager.hyprland.enable` is true, it is also loaded automatically.
        '';
      };

      configType = lib.mkOption {
        type = lib.types.enum [
          "auto"
          "lua"
          "hyprlang"
        ];
        default = "auto";
        description = ''
          Hyprland config syntax to generate. `"auto"` follows
          `wayland.windowManager.hyprland.configType` when present, defaults to
          `"hyprlang"` on legacy Home Manager modules without `configType`, and
          otherwise detects from `pkgs.hyprland` (`"lua"` on 0.57+).
        '';
      };

      talkMod = lib.mkOption {
        type = lib.types.str;
        default = "ALT";
        description = "Hyprland modifier for Fogg voice commands (`fogg down` / `fogg up`).";
      };

      talkKey = lib.mkOption {
        type = lib.types.str;
        default = "Alt_R";
        description = "Hyprland keysym for Fogg voice commands (`fogg down` / `fogg up`).";
      };

      dictateMod = lib.mkOption {
        type = lib.types.str;
        default = "ALT";
        description = "Hyprland modifier for Fogg offline dictation (`fogg dictate down` / `up`).";
      };

      dictateKey = lib.mkOption {
        type = lib.types.str;
        default = "Alt_L";
        description = "Hyprland keysym for Fogg offline dictation (`fogg dictate down` / `up`).";
      };
    };

    seedConfig = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Seed a writable `~/.config/fogg/config.toml` on activation if none exists yet.
        Allows interactive updates via `fogg settings`, `fogg config set`, and `fogg init`.
      '';
    };

    declarativeConfig = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Manage `~/.config/fogg/config.toml` declaratively as a read-only Nix store symlink
        merged from Fogg's defaults and `settings`.
      '';
    };

    settings = lib.mkOption {
      type = tomlFormat.type;
      default = { };
      description = ''
        TOML overrides merged over Fogg's default `config.toml` when seeding or
        declaratively generating `~/.config/fogg/config.toml`.
      '';
    };
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        home.packages = [ cfg.package ];

        xdg.configFile =
          lib.optionalAttrs cfg.declarativeConfig {
            "fogg/config.toml".source = renderedConfig;
          }
          // lib.optionalAttrs (cfg.hyprland.enable && effectiveHyprlandConfigType == "lua") {
            "hypr/fogg.lua".text = hyprlandLua;
          }
          // lib.optionalAttrs (cfg.hyprland.enable && effectiveHyprlandConfigType == "hyprlang") {
            "hypr/fogg.conf".text = hyprlandConf;
          }
          // lib.optionalAttrs cfg.pipewireEchoCancel.enable {
            "pipewire/pipewire.conf.d/99-fogg-echo-cancel.conf".source =
              "${cfg.package}/lib/fogg/pipewire/99-fogg-echo-cancel.conf";
          };

        home.activation.seedFoggConfig = lib.mkIf (cfg.seedConfig && !cfg.declarativeConfig) (
          lib.hm.dag.entryAfter [ "writeBoundary" ] ''
            cfgDir="${config.xdg.configHome}/fogg"
            cfgFile="$cfgDir/config.toml"
            if [ ! -e "$cfgFile" ] && [ ! -L "$cfgFile" ]; then
              run mkdir -p "$cfgDir" "$cfgDir/routes.d"
              run install -m 0600 "${renderedConfig}" "$cfgFile"
            fi
          ''
        );

        systemd.user.services = {
          fogg-overlay = lib.mkIf cfg.overlay.enable {
            Unit = {
              Description = "Fogg overlay: the spark shown while Fogg listens";
              PartOf = [ "graphical-session.target" ];
              After = [ "graphical-session.target" ];
            };
            Service = {
              ExecStart = "${foggBin} overlay";
              Restart = "on-failure";
              RestartSec = 2;
            };
            Install = {
              WantedBy = [ "graphical-session.target" ];
            };
          };

          fogg-tray = lib.mkIf cfg.tray.enable {
            Unit = {
              Description = "Fogg tray: persistent top-bar icon and menu";
              PartOf = [ "graphical-session.target" ];
              After = [ "graphical-session.target" ];
            };
            Service = {
              ExecStart = "${foggBin} tray run";
              Restart = "on-failure";
              RestartSec = 2;
            };
            Install = {
              WantedBy = [ "graphical-session.target" ];
            };
          };

          fogg-listen = lib.mkIf cfg.wake.enable {
            Unit = {
              Description = "Fogg wake word: listens for \"Fogg\"";
              PartOf = [ "graphical-session.target" ];
              After = [
                "graphical-session.target"
                "fogg-stt.service"
              ];
            };
            Service = {
              ExecStart = "${foggBin} listen";
              Restart = "on-failure";
              RestartSec = 3;
              RestartPreventExitStatus = 78;
            };
            Install = {
              WantedBy = [ "graphical-session.target" ];
            };
          };
        };
      }
      (lib.optionalAttrs hasHmHyprland {
        wayland.windowManager.hyprland.extraConfig = lib.mkIf (
          cfg.hyprland.enable && config.wayland.windowManager.hyprland.enable
        ) (
          lib.mkAfter (
            if effectiveHyprlandConfigType == "lua" then
              "\nrequire(\"fogg\")\n"
            else
              "\nsource = ${config.xdg.configHome}/hypr/fogg.conf\n"
          )
        );
      })
    ]
  );
}
