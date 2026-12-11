{ inputs, ... }:
{
  flake.modules.nixos.user-mestruble =
    { config, pkgs, ... }:
    {
      sops = {
        defaultSopsFile = ./sops-secrets.yaml;
        secrets = {
          "users/mestruble/password" = {
            neededForUsers = true;
          };
          "users/root/password" = {
            neededForUsers = true;
          };
        };
      };

      users.users = {
        root = {
          hashedPasswordFile = config.sops.secrets."users/root/password".path;
        };
        mestruble = {
          isNormalUser = true;
          # The shell module is zsh-only: its PATH extensions and session
          # variables only apply to zsh, so the login shell must match or half
          # of the user environment silently does not exist on servers.
          shell = pkgs.zsh;
          hashedPasswordFile = config.sops.secrets."users/mestruble/password".path;
          description = "Matt Struble";
          extraGroups = [
            "networkmanager"
            "wheel"
          ];
          openssh.authorizedKeys.keys = [
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEL+QzypEEYDWtg6jJ1siaNho4ZdwsczWwTZWySAZdkm"
            # sevro's dev-box key: the deploy target (plan phase 6) and the
            # terminal hop. A stolen key yields mestruble, not root: sudo is
            # passworded everywhere except deploy-rs's three calls.
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAzeaZnBFypd7mtQu1o+IdaHHTY6L3zMjN6GNu9UVF7Z"
          ];
        };
      };

      # The NixOS zsh module writes /etc/zshenv, which is what puts the nix
      # profile dirs on PATH for a login shell; the HM module alone does not.
      programs.zsh.enable = true;

      home-manager = {
        sharedModules = with inputs.self.modules.homeManager; [
          user-base
        ];
        users.mestruble.imports = [
          inputs.sops-nix.homeManagerModules.sops
        ];
      };
    };

  flake.modules.homeManager.user-base =
    { ... }:
    {
      home = {
        stateVersion = "23.11";
        username = "mestruble";
        homeDirectory = "/home/mestruble";
      };
    };
}
