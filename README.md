# DyadTetrade

DyadTetrade 是一个本机运行的 A 股交易与监控项目。可以先用合成行情检查 Paper 账本，再启动网页查看委托、成交、持仓和风控状态。默认执行模式为 `disabled`。下面的示例只使用模拟账户，无需安装券商 SDK 或登录 MiniQMT。

## 离线运行一笔模拟委托

在 PowerShell 中使用 Python 3.12。以下命令从空目录开始。

```powershell
git clone https://github.com/NatsumeShizuru/DyadTetrade.git
Set-Location DyadTetrade
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[trading]"
.\.venv\Scripts\python examples/paper_demo.py
```

[离线示例](examples/paper_demo.py) 从 100 万元模拟现金开始。每股 4 元，下一根分钟线的成交量为 1,000 股，参与率上限为 10%。300 股委托先成交 100 股，未成交的 200 股冻结 800 元。重复提交同一请求只保留一笔委托。

| 操作 | 可核对的结果 |
| --- | --- |
| 部分成交 | 成交额 400 元，佣金 5 元，剩余委托冻结 800 元 |
| 撤销余单 | 冻结归零，现金 999,595 元，持仓市值 400 元，总资产 999,995 元 |
| 下一交易日 | 前一天买入的 100 股转为可卖 |

示例在内存里运行，退出后即结束，不改动网页使用的 SQLite 账本。价格、参与率、费用和 T+1 都是本例的模拟假设。

## 启动本地工作台

在仓库根目录运行 API。已有账本请先停服务并备份数据库，再执行迁移。Paper 账本与监控共享进程内状态，使用单个 API 进程。

```powershell
$env:DYADTETRADE_EXECUTION_MODE = "paper"
$env:DYADTETRADE_ENABLE_LIVE_TRADING = "false"
$env:DYADTETRADE_ENABLE_QMT_LIVE_TRADING = "false"
.\.venv\Scripts\python -m alembic upgrade head
.\.venv\Scripts\python -m uvicorn dyadtetrade.api.main:app --host 127.0.0.1 --port 8000
```

API 文档位于 `http://127.0.0.1:8000/docs`。在另一个 PowerShell 窗口进入仓库根目录，使用 Node.js 22 的最新补丁版或 Node.js 24 运行前端。

```powershell
Set-Location frontend
npm ci
npm run dev
```

打开 `http://127.0.0.1:5173`。交易页可以查看 Paper 账户和活动委托，撤单需要再次确认。`dyadtetrade.api.main:app` 包含完整工作台接口。另一个入口 `dyadtetrade.api.public_app:app` 只接受 `disabled` 或 `paper`，提供精简演示接口。

## 模拟撮合与恢复

- `POST /api/v1/paper/market/bars` 每批接收同一时点的分钟线，标的不能重复，时间必须递增并保持时区口径一致。先送入行情，再用 `POST /api/v1/paper/orders` 提交委托。相同幂等键与相同请求返回原委托，同一键换参数会返回冲突。
- 分钟线订单最早在下一根可成交的 Bar 撮合。同一标的的委托按顺序共用本根 Bar 的成交量额度。逐笔行情按最新报价和相邻快照的成交量增量撮合，首次接收、重启或换日时先建立基线。日线快照仍可供策略计算。
- Paper 默认按成交额的 0.01% 计算佣金，每笔委托最低 5 元，卖出印花税参数为 0.05%。部分成交只补收累计费用差额。限价、停牌、涨跌停、资金冻结与持仓可用量都参与检查。
- `GET /api/v1/paper/snapshot` 返回模拟账户状态。重启后核对活动订单、已成交数量、剩余冻结、当日买入数量与风控开关。迁移 `20261212_23` 增加运行状态字段。旧版若只保存总冻结金额且有多笔未完成买单，无法唯一还原每笔冻结，恢复会中止。请在旧版逐笔核对并处理余单，保留备份后再升级。

## XtData 本地配置

仓库中的 `config/market_data.yaml` 只保存可公开、可移植的默认值。需要访问本机 MiniQMT 时，将
`config/market_data.local.example.yaml` 复制为 `config/market_data.local.yaml`，再填写本机
`userdata_mini`、QMT `datadir` 和 `site-packages` 路径。本地覆盖文件已被 Git 忽略，并会在环境变量
覆盖之前自动合并；也可以使用 `.env.example` 中的 `DYADTETRADE_DATA__QMT__*` 变量覆盖配置。

## 与 DyadResearch 的分工

```mermaid
flowchart LR
    X["MiniQMT / XtData"] -->|"受控下载与导入"| D["共享 SQLite\n唯一写入控制面"]
    D -->|"只读查询"| R["DyadResearch\nHistory · Factors · Backtests"]
    R -->|"StrategyReleaseBundle\nSchema + SHA-256 + approval"| I["Import gate"]
    M["Realtime / synthetic market events"] --> E["Trading Engine"]
    I --> E
    E --> O["OMS"] --> K["Risk + Kill Switch"] --> B["Paper / QMT gateway"]
    B --> L["Ledger + Reconciliation + Monitoring"]
```

[DyadResearch](https://github.com/NatsumeShizuru/DyadResearch) 负责历史只读查询、PIT 财务、因子、回测、复现和研究报告。DyadTetrade 负责 XtData 下载/共享导入控制面，以及实时与交易状态。两个项目不互相导入 Python 代码；研究端通过 loopback HTTP 请求同一个数据控制面，研究成果仍只通过 `contracts/strategy-release-bundle.schema.json` 描述的版本化发布包进入执行端。

### 交割单

非 Paper 工作台的交割单只读取账本中已导入或查询到的券商交割记录。起止日期按上海时间计算，含首尾两日。网页默认显示最近 500 条，费用及净清算按页面记录合计。若有更多记录，页面会提示。CSV 按同一条件分批导出全部匹配记录，`trade_date` 使用上海日期，`timestamp` 保留 UTC 偏移，账号仅显示末四位。

## 策略发布包

将 DyadResearch 导出的完整目录放在 `data/strategy_bundles/inbox/<bundle-name>`。可通过 `POST /api/v1/strategy-bundles/validate` 指定 `execution_target` 为 `paper` 校验，在 `data/strategy_bundles/receipts/` 查看收据。校验本身不启动策略或提交委托。

导入器核对[发布规范](contracts/strategy-release-bundle.schema.json)、文件清单、SHA-256、策略白名单、参数、运行时 API、数据能力和风险预算。参数 Schema 必须能在本地解析。草稿不能进入执行，`paper_approved` 只允许 Paper，标为合成数据的回测不能取得实盘批准。带 `strategy.py` 的包进入 QMT 环境还需要签名验证。校验和只能检验文件一致性，来源与审批仍需独立核实。

## 工程检查

测试会使用临时数据库。开发依赖包含仓库中保留的历史研究与回测模块所需的库。日常 Paper 运行只需要 `.[trading]`。

安装开发依赖和前端依赖后，Windows 可运行 `.\scripts\check_all.ps1 -SkipMiniQmt` 检查环境、迁移、接口契约、测试、前端和本机 HTTP 就绪状态。检查使用独立的 SQLite 和 DuckDB 路径。单独运行 `python scripts/check_environment.py` 默认检查交易依赖，`--profile dev` 包含开发和研究依赖，历史扩展清单只在 `--profile legacy` 下检查。

如有意修改 API，请运行 `python scripts/generate_openapi_types.py`，核对并同时提交 `reports/openapi.json` 与 `frontend/src/api/openapi.generated.ts`。使用 `--check` 只核对文件。

```powershell
.\.venv\Scripts\python -m pip install -e ".[trading,dev]"
.\.venv\Scripts\python -m ruff check .
.\.venv\Scripts\python -m ruff format --check .
.\.venv\Scripts\python -m mypy src/dyadtetrade
.\.venv\Scripts\python -m pytest --cov=dyadtetrade --cov-fail-under=75
Push-Location frontend
npm test
npm run lint
npm run build
npm audit --audit-level=high
Pop-Location
```

交易状态、账本、精度和受控发布见 [TRADING_STATE_MACHINE.md](docs/TRADING_STATE_MACHINE.md)、[ORDER_LEDGER.md](docs/ORDER_LEDGER.md)、[PRECISION_AND_ACCOUNTING.md](docs/PRECISION_AND_ACCOUNTING.md) 与 [FULL_MARKET_AUTOMATED_EXECUTION.md](docs/FULL_MARKET_AUTOMATED_EXECUTION.md)。许可证和安全政策见 [DEPENDENCY_LICENSES.md](DEPENDENCY_LICENSES.md)、[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 和 [SECURITY.md](SECURITY.md)。

## 使用范围

公开仓库保留了 QMT 适配器和受控发布逻辑。SDK、账户、私有行情和真实成交记录需要独立管理。离线演示与自动化测试只检验本地软件行为，不代表券商环境已通过验收。
