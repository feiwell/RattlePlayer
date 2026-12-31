# Contributing to RattlePlayer · 参与贡献

English and Chinese are welcome in issues and pull requests. Pick a small, independently reviewable change. You can contribute without installing Rattle.

| Start here | What to submit |
| --- | --- |
| [MP4 bounds](verified/mp4_box/README.md) | Trace a call to `extent` in [isobmff.rs](src/isobmff.rs). Check how the caller computes the remaining bytes. Add a synthetic boundary test. |
| [Frame cache](src/frame_cache.rs) | Model `reserve_future` with zero, one and two slots. Show which entries can be removed. Start from [existing tests](tests/frame_cache_test.rs). |
| [Proof review](verified/frame_layout/) | Compare the buffer size specification with its callers. List assumptions a caller must establish and what remains outside the proof. |

## Reproduce a change

1. Run `python -B tests/check.py` at the repository root with Python 3 and rustc on PATH. See [the adapter](tests/rust_host.py) for how shared source is compiled.
2. For Rattle work, see the [local setup](README.md#本机-wsl2-环境ubuntu-x86-64), [Rattle guide](.agents/skills/rattle/SKILL.md) and [AnTT guide](.agents/skills/antt/SKILL.md). The WSL scripts expect a preconfigured toolchain. Once configured, `wsl -d Ubuntu -e bash scripts/wsl.sh test` runs the performance build and regression suite.
3. Report the OS, toolchain versions, commands and outcome. For proof work, give the exact target, assumptions, claim and remaining open goals. Separate Rust tests, Rattle execution and machine-checked proofs. Flag any changed precondition, weakened guarantee or newly trusted assumption.
4. Use small synthetic inputs you can redistribute. Keep personal media, logs with private paths and build artifacts out of pull requests.

## 中文

可以先提交一个合成边界用例，或检查一处调用者是否满足契约。无需一次证明整个解码器。请在 PR 中写清改动、复测命令和结果。涉及证明时，请标出前提、已证明的结论和未完成的目标。默认性能版跳过证明，兼容测试和播放成功都不能代替证明。欢迎用中文提交问题或补充复现步骤。
