# cpu-idle-governor-handoff-validator

异构 P/E 核场景下的 governor 热更新交接参考实现与不变量验证器。零第三方
依赖，标准库 Python 3.10+。

## 解决的问题

任务迁移、CPU 热插拔、散热降频与 idle governor 热更新交错时，保证：

- 任务只落在指令集兼容且频率状态完整的 CPU 上；
- 旧 governor 无法覆盖新配置（纪元栅栏）；
- 频率样本不跨热插拔代次混用（代次标签）；
- 机柜功率上限与任务截止期同时满足才提频/派发；
- 功率余量、样本、核映射、等待队列全部有真实内存上限；
- 故障 5 秒内恢复，关键任务吞吐下降 ≤15%、P99 增幅 ≤20%。

## 运行

```bash
python3 -m handoff.demo                       # 基线 vs 危险交错场景
python3 -m unittest discover -s tests -v      # 24 个单元/场景测试
```

## 布局

- `handoff/`：有界容器、代次/纪元栅栏、采样存储、governor、功率模型、
  EDF 调度器、离散事件模拟器、指标与验证器
- `tests/`：有界内存、栅栏、代次隔离、能力放置、功率、热插拔、热更新、
  故障恢复与全场景 SLO 测试
- `docs/design.md`：架构、不变量论证与 SLO 验证方法
