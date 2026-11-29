# Developer shell scripts on macOS and Linux

Run host tools with syntax accepted by both BSD and GNU userlands. Keep Bash scripts compatible
with Bash 3.2, the version shipped with macOS. Commands executed by Android's shell and
commands specific to a Linux CI runner can use the tools available there.

1. Use `head -n N`, `tail -n N`, `grep -E` and `sed -E`. For an in-place edit with `sed`, supply a
   backup suffix. Use `wc -c < file` for a portable byte count.
2. Use `printf` for formatted or colored output. Quote filenames. When batching file arguments,
   skip the command for an empty list and preserve whitespace in each path.
3. Avoid Bash 4 features such as associative arrays, `mapfile`, and the `${name^}` expansion.
   Use a trailing `XXXXXX` template for temporary directories created with `mktemp -d`.
4. If a GNU-only utility is required, detect it and diagnose the missing dependency explicitly.
   Use Python when a portable shell implementation would be hard to validate.

The Gradle build, compile and lint wrappers source `scripts/dev/env.sh`. It selects a JDK 21 from
`JAVA_HOME`, known installation directories, macOS Java discovery, or `PATH` and checks the actual
Java version. Set `SHIZUKU_JDK_SEARCH_DIRS` to a colon-separated list to override the installation
directories.
