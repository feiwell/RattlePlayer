# RattlePlayer 项目开发约定

先读 [项目交接记录](docs/PROJECT.md) 和 [本机运行说明](README.md)。项目根目录是 D:\RattlePlayer；在这里编辑。WSL 中的 player 是构建副本，不是源目录。

## 官方技能

- 写 Rattle、优化播放核心、处理契约或验证错误：加载 `rattle`。如会话没有列出技能，直接阅读 [.agents/skills/rattle/SKILL.md](.agents/skills/rattle/SKILL.md)，并按需查阅其 references。
- 写 AnTT 定义、引理、证明或排查 AnTT 错误：加载 `antt`，或直接阅读 [.agents/skills/antt/SKILL.md](.agents/skills/antt/SKILL.md)。跨语言任务两者都用。
- 官方指引中的仓库根在 WSL 的 `$HOME/.local/share/rattleplayer/upstream`；`ANTT` 是其 `antt/`。项目的本机构建命令以 README 为准。不要把官方技能当成项目状态记录，也不要直接改上游副本。

## 开发与验证

核心播放逻辑优先自研。可以自行选择实现、实验性特性、系统接口和局部优化；改用现成播放内核、改变主要语言或其他重大路线变更先与用户确认。

采用渐进式验证。原型和排错可自行选用 `--unproved` 或仅对必要目标设 `proved = False`，无需逐次询问。尽量隔离到临时构建或单独目标，避免改变默认集成配置。无证明产物只用可信样本在受控环境测试，不作安全保证。

- 优先验证内存管理、文件解析、缓冲区、解码与音画同步；界面、配置、实验特性可先靠测试迭代。
- 临时跳过证明时，在 [验证记录](docs/PROJECT.md#验证记录) 写明原因、目标和受影响依赖、替代测试、恢复条件及后续计划。恢复后补记复测结果。
- 修改代码后运行相关测试；集成时优先在项目根目录执行 `wsl -d Ubuntu -e bash scripts/wsl.sh test`。如未能执行，说明原因。新增源文件或证明目录时同步更新 `scripts/wsl.sh` 中的 `prepare`，避免漏编。
- 分别报告 Rust 兼容测试、Rattle 构建模式、实际运行结果和已证明的性质。不要将未证明部分称为已证明，也不要把默认构建通过等同于功能正确性已证明。

重要进展、架构变动、未解决问题和复测命令写入 `docs/PROJECT.md`，只记录已经核实的事实。
