Prefix: SRV
Next: 7
### SRV-5 · P3 · Establish representative serving workloads and resource measurements

- **Area:** bench
- **Where:** src/main.rs:726, src/main.rs:1071, src/main.rs:1176, src/main.rs:1501
- **Problem:** No benchmark measures completed file, directory, Markdown, docs or archive requests, startup, or resource use; regressions have no performance baseline or attribution path.
- **Recommendation:** If performance becomes a project goal, build representative checked end-to-end workloads, record CPU, memory and I/O, and add profiling and paired comparison before setting gates.
- **Fix with:** bench-pyramid
- **Effort:** M

### SRV-6 · P3 · Terminal version output omits the owned maintainer footer

- **Area:** Owned-tool CLI
- **Where:** `src/main.rs`; `tests/help.rs`; `0086b352f168`; https://github.com/joshuarli/usr/blob/d90ae42ca55055ff4a665b861168ac77ee87feb9/dotfiles/base/.agents/standards/design-cli.md#owned-tools
- **Problem:** The provenance-verified macOS installation returned success for `srv --version` with stdout on a pseudoterminal. Its version response lacked the exact owned maintainer line. The redirected response also had no footer. Terminal version output is a support discovery path.
- **Recommendation:** Implement both `--version` and the `version` subcommand. Show the same maintainer footer once in both terminal responses. Preserve the existing redirected and structured version formats. Keep `-v` as an alias only where it already means version, and preserve verbose or other meanings elsewhere. Test both required forms on a PTY and under capture.
- **Fix with:** none
- **Effort:** S
