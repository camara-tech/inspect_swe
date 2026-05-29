{
  description = "inspect_swe - Software engineering agents for Inspect AI";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";

    # pyproject.nix: core Python build infrastructure used by uv2nix.
    # Allows downstream flakes to pin this alongside nixpkgs via:
    #   inputs.inspect-swe.inputs.pyproject-nix.follows = "pyproject-nix";
    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # uv2nix: ingests the uv.lock workspace and generates Nix derivations.
    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # build-system-pkgs: pre-built build-system packages (hatchling, setuptools …)
    # so sdist packages can be compiled without additional overrides.
    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # uv2nix_hammer_overrides: NixOS compatibility patches for ~3 400 compiled
    # Python wheels (aiohttp, pydantic-core, numpy, tiktoken, etc.).
    # Without these, pre-built wheels dynamically linked against generic glibc
    # fail to load on NixOS because the dynamic linker is not in the standard path.
    uv2nix-hammer-overrides = {
      url = "github:TyberiusPrime/uv2nix_hammer_overrides";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      flake-utils,
      uv2nix,
      pyproject-nix,
      pyproject-build-systems,
      uv2nix-hammer-overrides,
    }:
    flake-utils.lib.eachDefaultSystem (
      system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        lib = pkgs.lib;

        # Python 3.11 — the version used by the project (requires-python = ">=3.10").
        # Downstream flakes that want to override: pass python311 from their own
        # nixpkgs, which is automatically the case when they set
        #   inputs.inspect-swe.inputs.nixpkgs.follows = "nixpkgs";
        python = pkgs.python311;

        # ── uv workspace ───────────────────────────────────────────────────────
        # Loads pyproject.toml + uv.lock from the repository root.
        # All packages (workspace members + PyPI deps) are derived from this.
        workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };

        # Generate a Nix overlay from uv.lock.
        # sourcePreference = "wheel" downloads pre-built binary wheels instead of
        # compiling from source, which is faster and avoids native toolchain deps.
        # uv2nix-hammer-overrides below handles NixOS linker compatibility for
        # those compiled wheels.
        overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };

        # ── Python package set ─────────────────────────────────────────────────
        # pythonBase is an empty scope that knows how to build pyproject.nix-style
        # packages.  We then layer overlays on top:
        #   1. pyproject-build-systems: build tools (hatchling, setuptools, flit …)
        #   2. overlay: all packages declared in uv.lock
        #   3. uv2nix-hammer-overrides: autoPatchelfHook + rpath fixes for compiled wheels
        #   4. localOverlay: project-specific adjustments
        pythonBase = pkgs.callPackage pyproject-nix.build.packages { inherit python; };

        # Overlay that applies project-specific overrides on top of everything else.
        localOverlay =
          final: prev: {
            # inspect-swe is the local workspace package (editable in uv.lock).
            # Nix builds strip the .git directory, so hatch-vcs cannot determine the
            # version from git tags.  Set it explicitly from _version.py instead.
            # Update this string whenever you bump the release tag.
            inspect-swe = prev.inspect-swe.overrideAttrs (old: {
              # Restrict the source tree to only what hatchling needs to build the
              # wheel, so unrelated file changes (docs, tests) do not trigger rebuilds.
              src = lib.fileset.toSource {
                root = ./.;
                fileset = lib.fileset.unions [
                  ./src
                  ./pyproject.toml
                  ./README.md
                ];
              };

              env = (old.env or { }) // {
                # Suppress hatch-vcs git query; use this exact version string.
                HATCH_VCS_PRETEND_VERSION = "0.1.dev315";
              };
            });
          };

        pythonSet = pythonBase.overrideScope (
          lib.composeManyExtensions [
            pyproject-build-systems.overlays.wheel
            overlay
            (uv2nix-hammer-overrides.overrides pkgs)
            localOverlay
          ]
        );

        # ── Package outputs ────────────────────────────────────────────────────
        # A self-contained virtual environment containing inspect-swe and all of
        # its runtime dependencies.  This is what most consumers want:
        #
        #   nix build github:camara-tech/inspect_swe
        #   nix build github:camara-tech/inspect_swe#inspect-swe
        inspectSweEnv = pythonSet.mkVirtualEnv "inspect-swe-env" workspace.deps.default;

      in
      {
        # ── packages ───────────────────────────────────────────────────────────
        packages = {
          # Full virtual-env (inspect-swe + all runtime deps) — the recommended
          # output for downstream flakes that want to use inspect_swe.
          default = inspectSweEnv;
          inspect-swe = inspectSweEnv;

          # The unwrapped Python package derivation.  Use this when you want to
          # compose inspect-swe into your own Python environment rather than
          # consume the bundled virtual environment:
          #
          #   pythonSet = pkgs.python311.withPackages (ps: [
          #     inputs.inspect-swe.packages.${system}.inspect-swe-lib
          #   ]);
          inspect-swe-lib = pythonSet.inspect-swe;
        };

        # ── devShells ──────────────────────────────────────────────────────────
        # The dev shell intentionally keeps the uv-managed workflow intact so that
        # `uv run`, `uv sync`, and IDE integrations all continue to work.  The
        # uv2nix virtual environments above are for *packaging*, not development.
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
