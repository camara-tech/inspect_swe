{
  description = "inspect_swe - Software engineering agents for Inspect AI";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
      in
      {
        devShells.default = pkgs.mkShell {
          buildInputs = with pkgs; [
            python311
            uv
            ruff
            python311Packages.mypy
            git
            # Provides libstdc++.so.6 needed by pip-installed compiled extensions (numpy, etc.)
            stdenv.cc.cc.lib
          ];

          shellHook = ''
            uv sync --all-extras --quiet
            source .venv/bin/activate
            # Restore nix-managed tools to front of PATH; PyPI pre-built binaries
            # (ruff, mypy) are dynamically linked for generic Linux and won't run on NixOS.
            export PATH="${pkgs.ruff}/bin:${pkgs.python311Packages.mypy}/bin:$PATH"
            # Expose libstdc++ for compiled Python extension wheels (numpy, etc.)
            export LD_LIBRARY_PATH="${pkgs.stdenv.cc.cc.lib}/lib:''${LD_LIBRARY_PATH:-}"
            # Clear PYTHONPATH set by nix so the venv's site-packages are used exclusively.
            unset PYTHONPATH
            echo "inspect_swe dev environment ready (Python $(python --version))"
          '';
        };
      }
    );
}
