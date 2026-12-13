# 命令行工具

[文档首页](README.md) · [快速开始](getting-started.md)

当前使用单个`.xe`入口文件。下面命令以`examples/core/main.xe`为例；
命令行工具中的项目或兼容选项，不扩大本版的模块、可见性或FFI语法范围。

| 命令 | 作用 |
| --- | --- |
| `./xe --version` | 显示编译器版本与语法标识 |
| `./xe doctor --cc gcc` | 检查解释器及C工具链 |
| `./xe ast 文件 -o 输出` | 输出源码AST JSON，尚不代表程序已通过语义检查 |
| `./xe check 文件` | 检查名字、类型、初始化、转移及已接入的来源规则 |
| `./xe check 文件 --strict-lifetimes` | 将指针生命周期风险诊断作为错误处理 |
| `./xe emit-c 文件 -o 输出.c` | 检查并生成C源码 |
| `./xe build 文件 --cc gcc -o 程序` | 生成本机可执行文件 |
| `./xe run 文件 --cc gcc` | 构建后执行 |

```sh
./xe check examples/core/main.xe
./xe ast examples/core/main.xe -o target/main.ast.json
./xe emit-c examples/core/main.xe -o target/main.c
./xe build examples/core/main.xe --cc gcc -o target/main
./xe run examples/core/main.xe --cc gcc --release
```

`--release`采用优化构建，整数溢出和边界失败规则仍相同。
`--rebuild`跳过可执行文件缓存；`--sanitize`对安全程序启用ASan/UBSan，并保留默认泄漏检测。
`run --timeout 秒数`限制这次执行时间。生成物默认保存在`target/`。

## 严格生命周期检查

建议在持续集成和准备分发程序时开启。这个选项只对本次命令生效，检查和构建时都可以指定。

```sh
./xe check examples/core/main.xe --strict-lifetimes
./xe build examples/core/main.xe --strict-lifetimes --release --cc gcc
```

`check`、`lint`、`emit-c`、`build`、`run`、`test` 和 `doc` 的 Core 源码检查都接受这个选项。
也可把它放在子命令之前。`ast` 不进行语义检查，`test --compiler` 运行的是编译器自身的测试，
两者和旧版 `legacy` 都不能与该选项组合。

默认模式下的 `XE-PTR-0001`、`XE-PTR-0002`、`XE-PTR-0003` 警告在严格模式下会使编译失败。
错误码和源码位置保持一致。`XE-PTR-0004`（已知短来源逃逸）始终是错误。
切换模式会重新检查并区分构建缓存。严格检查失败时，`run` 不会执行以前构建的程序。
它不插入运行时指针检查，也不承诺所有指针访问都安全。见[普通指针](language/05-pointers.md)。

## 诊断与退出码

`--message-format=json`用于读取结构化诊断；文本是默认格式。
`check`无诊断时将JSON报告写入stdout，有诊断时写入stderr。
只有warning时仍返回0；调用工具应同时读取诊断的severity，不能仅看退出码。

检查错误返回1，命令行用法错误通常返回2。运行时panic报告错误并终止；
本版不进行栈展开析构。细节见[支持与失败边界](support.md)。

JSON AST采用schema_version=1；syntax_version用于区分语法版本。
诊断提供code、severity和源码span。生成C的名字与布局不是公开稳定接口。

## 其他工具

`fmt`只做保守的缩进整理；`fmt --check`检查是否需要整理，不承诺完整规范化格式。
`lint`包含语义检查；`doc`可生成声明清单，但不代表未支持的pub或模块语法已经开放。
`clean --dry-run`列出工具记录的可清理产物；`clean`不会任意递归删除项目目录。
完整选项可用`./xe 命令 --help`查询。
