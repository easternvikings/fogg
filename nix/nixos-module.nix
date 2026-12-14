self:
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.programs.fogg;
  defaultPackage = self.packages.${pkgs.stdenv.hostPlatform.system}.fogg;
  foggBin = lib.getExe cfg.package;
in
{
  options.programs.fogg = {
    enable = lib.mkEnableOption "Fogg offline voice dictation and Hyprland voice commands";

    package = lib.mkOption {
      type = lib.types.package;
      default = defaultPackage;
      defaultText = lib.literalExpression "inputs.fogg.packages.\${pkgs.stdenv.hostPlatform.system}.fogg";
      description = "The Fogg package to install system-wide.";
    };

    enableNixLd = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Enable `programs.nix-ld` with common C/C++ and audio shared libraries so
        optional `uv`-provisioned runtimes (`faster-whisper`, `kokoro-onnx`) can
        load manylinux wheels cleanly. Default Transducer STT (`sherpa-onnx`) uses
        Nix-native libraries and works even if this option is disabled.
      '';
    };

    enableUserUnits = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Install system-wide systemd user units (`fogg-overlay`, `fogg-tray`, `fogg-listen`).
        Leave disabled when managing user services with `homeManagerModules.default`.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    programs.nix-ld = lib.mkIf cfg.enableNixLd {
      enable = lib.mkDefault true;
      libraries = with pkgs; [
        stdenv.cc.cc.lib
        zlib
        glibc
        alsa-lib
        libpulseaudio
        openssl
        espeak-ng
      ];
    };

    systemd.user.services = lib.mkIf cfg.enableUserUnits {
      fogg-overlay = {
        description = "Fogg overlay: the spark shown while Fogg listens";
        partOf = [ "graphical-session.target" ];
        after = [ "graphical-session.target" ];
        wantedBy = [ "graphical-session.target" ];
        serviceConfig = {
          ExecStart = "${foggBin} overlay";
          Restart = "on-failure";
          RestartSec = 2;
        };
      };

      fogg-tray = {
        description = "Fogg tray: persistent top-bar icon and menu";
        partOf = [ "graphical-session.target" ];
        after = [ "graphical-session.target" ];
        wantedBy = [ "graphical-session.target" ];
        serviceConfig = {
          ExecStart = "${foggBin} tray run";
          Restart = "on-failure";
          RestartSec = 2;
        };
      };

      fogg-listen = {
        description = "Fogg wake word: listens for \"Fogg\"";
        partOf = [ "graphical-session.target" ];
        after = [
          "graphical-session.target"
          "fogg-stt.service"
        ];
        serviceConfig = {
          ExecStart = "${foggBin} listen";
          Restart = "on-failure";
          RestartSec = 3;
          RestartPreventExitStatus = 78;
        };
      };
    };
  };
}
