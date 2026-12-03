{
  nixConfig = {
    trusted-substituters = [
      "https://cachix.cachix.org"
      "https://nixpkgs.cachix.org"
      "https://nix-community.cachix.org"
    ];
    trusted-public-keys = [
      "cachix.cachix.org-1:eWNHQldwUO7G2VkjpnjDbWwy4KQ/HNxht7H4SSoMckM="
      "nixpkgs.cachix.org-1:q91R6hxbwFvDqTSDKwDAV4T5PxqXGxswD8vhONFMeOE="
      "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
      "nix-community.cachix.org-1:mB9FSh9qf2dCimDSUo8Zy7bkq5CX+/rkCWyvRCYg3Fs="
    ];
  };

  inputs = {
    flake-parts.url = "github:hercules-ci/flake-parts";
    import-tree.url = "github:vic/import-tree/4ebb10ae17d5f1ad366e7aef5b92cb8eecf24f69";
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";
    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    home-manager = {
      url = "github:nix-community/home-manager/master";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    autoaspm = {
      url = "git+https://git.notthebe.ee/notthebee/AutoASPM";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    deploy-rs = {
      url = "github:serokell/deploy-rs";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    disko = {
      url = "github:nix-community/disko";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # The channel URL always serves its newest release; flake.lock records the
    # per-release URL the host names in a Link header, so the pin survives newer
    # previews. The stable channel has no tagged release yet.
    rex = {
      url = "https://pkgs.superlogical.com/rex/nix/preview.tar.gz";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # The pi agent's home-manager module, exported by dotfiles/docs/home-modules.md.
    # `dir=` because that flake lives in the nix-darwin/ subdirectory. llm-agents —
    # an input of dotfiles, not of here — keeps its own nixpkgs: cache.numtide.com
    # holds pi builds for the revision llm-agents pins, and following nixpkgs here
    # would rebuild pi from source on every nixpkgs bump.
    dotfiles = {
      url = "github:mattstruble/dotfiles?dir=nix-darwin";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.home-manager.follows = "home-manager";
      inputs.sops-nix.follows = "sops-nix";
    };
    ai-agents.url = "github:mattstruble/nix-ai-agents";
    skills-mattpocock = {
      url = "github:mattpocock/skills";
      flake = false;
    };
    skills-mattstruble = {
      url = "github:mattstruble/skills";
      flake = false;
    };
  };

  outputs = inputs:
    inputs.flake-parts.lib.mkFlake { inherit inputs; } ((inputs.import-tree ./nix) // {
      perSystem = { system, ... }: {
        apps.deploy-rs = inputs.deploy-rs.apps.${system}.deploy-rs;
      };
    });
}
