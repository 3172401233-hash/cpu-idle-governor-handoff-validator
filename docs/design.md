# 异构 CPU governor 交接：设计与正确性论证

## 1. 问题分解

故障描述包含四条互相纠缠的时间线：

1. **热插拔时间线**：CPU 下线/上线，代次（generation）变化。
2. **配置时间线**：idle governor 热更新，配置纪元（epoch/config_seq）变化。
3. **频率采样时间线**：样本来自不同时刻、不同代次。
4. **功率/散热时间线**：机柜功率上限与热降频动态收紧可用频率。

调度器的错误本质是把不同时间线的数据当作同一时间线使用。设计的核心因此是
**让每条数据自带版本，并在唯一权威处做版本校验**，而不是依赖调用方的纪律。

## 2. 架构与模块职责

| 模块 | 职责 |
| --- | --- |
| `bounded.py` | `BoundedList`/`BoundedMap`/`BoundedRing`，所有有界资源的硬上限容器 |
| `model.py` | CPU/OPP、任务/作业、配置；能力位掩码与利用率→频率策略 |
| `fence.py` | `GenerationRegistry`：CPU 代次与配置纪元的唯一权威，所有写操作的栅栏 |
| `sample_store.py` | 带代次标签的采样环 + 带栅栏的已提交频率状态 |
| `governor.py` | governor 副本；每次写入都先换取 token，旧 governor 写入被拒绝并审计 |
| `power.py` | 机柜功率模型；任何频率方案先做全机可行性检查再落地 |
| `scheduler.py` | 能力过滤 + 完整状态过滤 + EDF + 功率/截止期联合可行性 |
| `simulator.py` | 离散事件驱动，确定性复现四种事件交错 |
| `metrics.py` | 关键任务吞吐、P99、故障恢复时间统计 |
| `validator.py` | 独立于调度器内部记账，重放 trace 校验全部不变量与 SLO |

## 3. 不变量如何保证

### 3.1 任务只能运行在能力兼容的 CPU 上

`Scheduler.eligible_cpus` 用位掩码 `supports(cpu.capabilities, required_caps)`
过滤；不兼容的 CPU 不进入候选集，作业只能留在有界等待队列。验证器重放
`dispatch` trace 独立复核，形成第二道证据。

### 3.2 频率状态必须完整才可调度

`SampleStore.has_complete_state` 同时要求：

- CPU 当前在线；
- 已提交频率属于当前热插拔代次和当前配置纪元；
- 至少存在一个当前代次的样本。

重新上线的 CPU 立即调用 `invalidate_on_reonline` 清除已提交指针，在新
governor 观察到它之前不可接收任何作业。

### 3.3 旧 governor 不能覆盖新配置

每次配置激活都使 `GenerationRegistry` 的纪元严格递增。governor 每次 tick
都用自己缓存的 `config_seq` 换取 `FenceToken`；缓存过期则
`token_for` 直接抛 `StaleWriteError`，写入路径 `check_write` 再次校验纪元。
旧 governor 可以继续运行，但每个写动作都被拒绝并计入可审计计数，无法触碰
频率真值。

### 3.4 频率样本不能跨热插拔代次混用

每个 `FreqSample` 携带 `generation`；`current_samples` 只返回与当前代次
匹配的样本，代次不符的记录在逻辑上不可见，向旧代次写入则抛
`StaleGenerationError`。采样环容量固定（`BoundedRing`），内存有真实上限。

### 3.5 功率上限与截止期同时满足

调度器对每个候选 OPP 调用 `RackPowerModel.feasible_points`，它把该 CPU 的
假设频率叠加到**全机已提交方案**上做整柜功率检查；通过后再用与执行模型
一致的整数服务量公式核算最坏完成时间。只有功率可行且
`completion <= deadline` 的 OPP 才会被提交。热降频路径同样走功率钳制，
不允许绕过。

governor 自身只允许**释放**频率（空闲时降一档），繁忙 CPU 不降频，且从不
主动升频——升频必须经过调度器的全机功率检查，从根上消除“为了升频突破
机柜功率”的路径。

## 4. 有界资源论证

| 资源 | 上界 | 溢出行为 |
| --- | --- | --- |
| 等待任务内存 | `max_waiting`（默认 1024） | 满则 admission reject，背压而非增长 |
| 运行映射 | `max_running`（默认 4096） | 受物理 CPU 数与容量双重约束 |
| 每 CPU 频率样本 | `samples_per_cpu`（默认 16） | 环形覆盖最旧样本 |
| 已提交频率映射 | CPU 数上限 | 每 CPU 至多一条当前状态 |
| 功率余量 | 每 tick 计算，恒为 `cap - committed` | 负值即记为功率违约事件 |

## 5. 故障模型与 5 秒恢复

- **governor 崩溃**：热备副本 `standby_governor` 持有相同确定性策略，在主副本
  `alive=False` 的同一 tick 接管采样与提交，频率状态不中断；看门狗在
  `recovery_delay_ms` 内重启主副本。场景验证最坏恢复 2500ms（< 5000ms）。
- **调度器崩溃**：运行中作业的频率状态仍由 governor 维持，调度器在
  `recovery_delay_ms` 后恢复 EDF 决策；等待队列与映射持久存在于有界容器中。

## 6. SLO 论证方式

验证器以无扰动稳态场景为基线，对照危险交错场景：

- 关键任务吞吐 = 完成数 / 释放数，下降比例阈值 15%；
- 关键任务 P99 延迟相对基线增幅阈值 20%；
- 未受影响任务（`bulk-base`）零截止期 miss；
- 恢复时间、功率违约、跨代次样本、旧 governor 成功写入均为硬断言。

参考场景实测（`python3 -m handoff.demo`）：吞吐下降 0%、P99 增幅 0%、
功率零违约、恢复 2500ms，全部 11 项检查通过。

## 7. 运行方式

```bash
python3 -m handoff.demo
python3 -m unittest discover -s tests -v
```

实现零第三方依赖，仅使用标准库。
