# 数据来源

本项目使用的输入数据均为公开市场数据快照，不包含账户信息、API Key、Cookie 或私有交易记录。

## Gate `MU_USDT`

来源：Gate API v4。

- 合约参数：`GET /api/v4/futures/usdt/contracts/MU_USDT`
- 30 分钟 K 线：`GET /api/v4/futures/usdt/candlesticks`
- 历史资金费率：`GET /api/v4/futures/usdt/funding_rate`

相关快照：

- `data/gate_mu_contract.json`
- `data/gate_mu_funding.json`
- `data/gate_mu_30m_*.json`
- `data/gate_mu_30m_warm_*.json`

Gate 公共 API 对细粒度历史 K 线存在最近 10,000 根限制，因此完整三个月日内比较使用 30 分钟粒度，而不是 5 分钟粒度。

## Nasdaq MU

来源：Nasdaq MU 历史行情接口。

- 标的：Micron Technology, Inc.（NASDAQ: MU）
- 文件：`data/nasdaq_mu_daily.json`
- 区间：2026-04-10 至 2026-07-10
- 记录：62 个交易日

真实股票增长按 2026-04-10 开盘价 420.29 美元至 2026-07-09 收盘价 991.64 美元计算，价格增长为 135.94%，不含股息。

## 数据完整性说明

- 回测程序按照时间戳去重并排序 Gate K 线。
- 美股常规时段按美东夏令时 09:30–16:00，即 UTC 13:30–20:00 聚合。
- 回测区间内的美股休市日由程序明确排除。
- 原始 JSON 快照随仓库保存，以避免公共 API 历史窗口滚动后无法复现结果。
