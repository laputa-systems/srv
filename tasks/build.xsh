##! Build one srv release target and test it. Run it with bootstrap/buildlib-tasks.
const RELEASE = ["build", "--locked", "--profile", "dist", "-Z", "build-std=std", "-Z", "build-std-features="]
const RELEASE_FLAGS = "-Zlocation-detail=none -Zunstable-options -Cpanic=immediate-abort"
const TEST = ["--locked", "--quiet"]

proc run_program(program: Str, arguments: List[Str]) -> Result[Unit, Error] {
  let status = process.run(process.command_argv(program, arguments))?
  exit status.shell_code()? unless status.ok
}

# Cargo for a Linux target that links the Crabc libc pinned in crabc.lock.json.
proc crabc_cargo(target: Str, options: List[Str], arguments: List[Str]) -> Result[Unit, Error] {
  let entry = f"{env.get("XSH_MODULE_PATH")?}/crabc_cargo.xsh"
  let xsh = p"/proc/self/exe".readlink()?.display()
  let pins = ["--lock", "tasks/crabc.lock.json", "--target", target, "--cache", ".work/crabc"]
  run_program(xsh, ["xsh", entry, "--", "--"] + pins + options + ["--"] + arguments)
}

# The tests run on this machine, so a Linux target must have its architecture.
proc linux_release(target: Str) -> Result[Unit, Error] {
  let binary = f"target/{target}/dist/srv"
  env ({[f"CARGO_TARGET_{target.upper().replace("-", with: "_")}_RUSTFLAGS"]: RELEASE_FLAGS}) {
    crabc_cargo(target, ["--binary", binary], RELEASE)?
  }
  print fp"{binary}.crabc-link.json".read_text()?
  crabc_cargo(target, [], ["test", "-Z", "build-std=std"] + TEST)?
  fp"{binary}".copy(to: fp"srv-{target}-static", overwrite: true)?
}

proc macos_release(target: Str) -> Result[Unit, Error] {
  let binary = f"target/{target}/dist/srv"
  env ({CARGO_TARGET_AARCH64_APPLE_DARWIN_LINKER: "clang"}) {
    # RUSTFLAGS replaces the flags in .cargo/config.toml, so the one for macOS is repeated.
    env ({RUSTFLAGS: f"{RELEASE_FLAGS} -Clink-arg=-Wl,-dead_strip_dylibs"}) {
      run_program("cargo", ["cargo", "clean", "-p", "srv", "--profile", "dist", "--target", target])?
      run_program("cargo", ["cargo"] + RELEASE + ["--target", target])?
    }
    run_program("cargo", ["cargo", "test", "--release"] + TEST)?
  }
  fp"{binary}".copy(to: fp"srv-{target}", overwrite: true)?
}

cli main(target: Str) {
  let scratch = fs.cwd()? / ".work/tmp"
  scratch.mkdir(parents: true)?
  env ({TMPDIR: scratch.display()}) {
    if target.ends_with("-linux-musl") {
      linux_release(target)?
    } else if target == "aarch64-apple-darwin" {
      macos_release(target)?
    } else {
      fail f"unsupported release target: {target}"
    }
  }
}
