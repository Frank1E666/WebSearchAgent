# v2 证据标注离线复核

日期：2026-12-07，Asia/Shanghai。复核人为助手，未经人工语义验收。

本次完整检查 20 题、25 段，仅缩短 4 题的 5 段。问题、参考答案、答案类型、25 个证据组、公开输入与 18 份网页/许可快照不变。未调用真实模型，未重新运行搜索或网页读取。

证据总字符：4552 → 4068。长度下降只说明去除了旁支；不是质量指标。

评分仍要求引文在允许来源中逐字存在，并完整覆盖必要 span；不会把含关键词的短子串当作语义正确。解释题仍待人工语义评审。跨段支持链与关键条件保留。

## 逐题复核

### webdev_001 — 缩短

asyncio.wait_for(aw, timeout) 超时后会怎样处理 aw？为什么实际等待时间可能大于 timeout？

问题只要求超时取消/TimeoutError，以及等待实际取消的因果关系；shield 避免取消和取消中异常传播不是这两个问题的必要证据。

- `timeout_action`：[23169, 23287) / 118 字符 → [23169, 23229) / 60 字符。

原标注：

```text
If a timeout occurs, it cancels
aw
and raises
TimeoutError
.
To prevent
aw
from being cancelled, wrap it in
shield()
.
```

v2：

```text
If a timeout occurs, it cancels
aw
and raises
TimeoutError
.
```

- `wait_for_cancellation`：[23288, 23461) / 173 字符 → [23288, 23398) / 110 字符。

原标注：

```text
The function will wait until the future is actually cancelled,
so the total wait time may exceed the
timeout
. If an exception
happens during cancellation, it is propagated.
```

v2：

```text
The function will wait until the future is actually cancelled,
so the total wait time may exceed the
timeout
.
```

### webdev_002 — 保留

Task.cancel() 是否保证任务一定取消？如果协程决定抑制取消异常，文档要求它还调用什么方法？

保留两组完整取消条件链：协程可以抑制取消、cancel 不保证成功，以及决定抑制时需额外 uncancel。不能只保留方法名而删掉前提。

### webdev_003 — 保留

这份文档规定，wait_for 的 timeout=1 秒时，等待取消最多还可以额外耗时多少毫秒？

原文没有取消处理额外耗时的固定毫秒上界；保留限定页面下无答案标注，不以文档定性描述推出数值。

### webdev_004 — 保留

dataclasses.field 的 metadata 会用哪个类型包装，从而提供只读视图？

保留 metadata 的指代上下文，以及 MappingProxyType/read-only 的连贯说明；只截方法名不能同时说明处理对象与只读作用。

### webdev_005 — 缩短

dataclass 的 frozen=True 是否意味着对象真正不可变？为什么生成的 __init__ 会有一点性能损耗？

保留不能创建真正不可变对象、frozen=True 模拟不可变两项事实；删去未被问到的 setter/deleter 抛错旁支。初始化不能简单赋值且必须 object.__setattr__ 的第二组保持原样。

- `emulated_immutability`：[22598, 22901) / 303 字符 → [22598, 22749) / 151 字符。

原标注：

```text
It is not possible to create truly immutable Python objects.  However,
by passing
frozen=True
to the
@dataclass
decorator you can
emulate immutability.  In that case, dataclasses will add
__setattr__()
and
__delattr__()
methods to the class.  These
methods will raise a
FrozenInstanceError
when invoked.
```

v2：

```text
It is not possible to create truly immutable Python objects.  However,
by passing
frozen=True
to the
@dataclass
decorator you can
emulate immutability.
```

### webdev_006 — 保留

这份文档给出的 frozen=True 初始化性能损耗的精确百分比是多少？

原文仅定性说明 tiny penalty，没有固定百分比；保留无答案，不把主观小幅理解成量化值。

### webdev_007 — 保留

PurePath.is_relative_to() 会读取文件系统，并把 .. 先解析成真实上级目录再判断吗？

两项否定（不访问文件系统、不特殊处理 ..）都直接对应问题，当前一句已足够紧凑且完整，保留。

### webdev_008 — 缩短

Path.resolve(strict=False) 遇到不存在的路径部分时，如何构造返回路径？

只问 strict=False，保留该明确前提以及尽可能解析/剩余路径不检查存在性；删去 strict=True/OSError 分支。

- `non_strict_resolution`：[24713, 24938) / 225 字符 → [24812, 24938) / 126 字符。

原标注：

```text
If a path doesn’t exist or a symlink loop is encountered, and
strict
is
True
,
OSError
is raised.  If
strict
is
False
, the path is
resolved as far as possible and any remainder is appended without checking
whether it exists.
```

v2：

```text
If
strict
is
False
, the path is
resolved as far as possible and any remainder is appended without checking
whether it exists.
```

### webdev_009 — 保留

这份文档保证，对任意机器上十万个路径执行 Path.resolve()，最多需要多少毫秒？

原文没有指定 10 万条路径处理时间上界；保留无答案，不能把方法行为当作性能保证。

### webdev_010 — 保留

sqlite3.Connection.iterdump 的 filter 参数是哪个 Python 版本新增的？

版本号和 filter 参数新增说明必须一起保留，防止将其他 version change 当作本参数版本。

### webdev_011 — 保留

Connection.backup() 可以在数据库被其他客户端或同一连接并发访问时工作吗？

保留其他客户端或同一连接并发访问两类条件，不将只出现 backup 字样当作并发支持证明。

### webdev_012 — 保留

sqlite3 参数替换的 qmark 和 named 两种占位符，对传入参数的类型、数量或键有什么不同要求？

qmark 的序列/数量匹配/异常和 named 的 dict/键覆盖/多余项三类约束均对应题目，全部保留。

### webdev_013 — 保留

调用 Executor.shutdown(wait=False, cancel_futures=True)，是否意味着 Python 程序可以马上退出，并且已经运行的任务也会被取消？

必须同时证明 wait=False 不保证进程立即结束，以及 cancel_futures 只取消未开始的任务、不取消运行或完成的任务；两个条件段均保留。

### webdev_014 — 保留

文档中 max_workers=1 的 wait_on_future 示例，为什么在任务里面对新提交的 future 调用 result() 会死锁？

保留单 worker、内部 submit 与阻塞 result 的同一代码示例；只摘 deadlock 注释会丢失资源等待形成的原因。

### webdev_015 — 保留

json.loads 同时设置 object_hook 和 object_pairs_hook 时，哪个优先？

保留 object_pairs_hook 优先级，以及 loads 与 load 的行为等价桥接段；题目问 loads，而优先级段位于 load 描述，不能删掉该桥接。

### webdev_016 — 保留

这份 json 文档为 json.loads 解析 1 MB 文件承诺的统一最低吞吐量是多少 MB/s？

页面没有 JSON 解码每秒吞吐保证；保留无答案，吞吐依赖输入及环境，不能由接口说明推算。

### webdev_017 — 保留

把攻击者控制的 username 传给 urljoin("https://website.com/users/", username)，结果一定仍在 website.com 吗？为什么？

保留绝对 URL 覆盖 hostname/scheme 的前提，以及 attacker-controlled username 的具体例子；避免只摘 not secure 而丢失攻击成立条件。

### webdev_018 — 缩短

使用 urlencode 时，如果想让空格编码为 %20 而不是 +，文档列出的 quote_via 替代函数是什么？

问题只问经 quote_via 将空格编码成 %20 的函数；保留 quote_via→quote()→%20 的关系，删去斜杠不编码及 safe 参数控制的旁支。

- `quote_via_option`：[24073, 24283) / 210 字符 → [24073, 24171) / 98 字符。

原标注：

```text
An alternate function that can be
passed as
quote_via
is
quote()
, which will encode spaces as
%20
and not encode ‘/’ characters.  For maximum control of what is quoted, use
quote
and specify a value for
safe
.
```

v2：

```text
An alternate function that can be
passed as
quote_via
is
quote()
, which will encode spaces as
%20
```

### webdev_019 — 保留

对于 defaultdict(list)，d[missing_key] 和 d.get(missing_key) 在缺失键时是否都会调用 list 工厂？请说明差异。

保留默认工厂写入字典、缺失下标访问调用 __missing__、get 不调用默认工厂的完整链条；较长但各部分对应不同必要条件，不为缩短而拆掉。

### webdev_020 — 保留

ChainMap 查找键与修改键时会操作哪些底层映射？如果底层映射在外部被修改，ChainMap 会反映变化吗？

保留逐层查找/只改第一层与底层映射按引用关联两组机制；否则不能回答外部修改是否可见。

## 同一归档回答重评（仅标注诊断）

原始 `artifacts/rwp1207/s1/records.jsonl` 及原分数完整保留。以下 v2 分数只因更改标注而变化，不是新模型运行、正确率提升或策略效果对比。

- `chunk` / `webdev_001`：覆盖 0.0 → 1.0；引文来源有效率 1.0 → 1.0；语义结论 `pending_human_review`。
- `chunk_recall` / `webdev_001`：覆盖 0.0 → 1.0；引文来源有效率 1.0 → 1.0；语义结论 `pending_human_review`。
- `prefix` / `webdev_001`：覆盖 None → None；引文来源有效率 None → None；语义结论 `not_scorable_invalid_output`。

chunk 回答把“实际取消”扩写成“完成所有清理工作”，仍需要人工核对；覆盖满分不能证明此扩写准确。prefix 没有合法模型回答，此次标签修订不能救回格式失败。

## 可复核标识

- v1 fingerprint：`34b5543f2bb12c1cfa77b9529315cf9c1619a7b2188cf899d53294bc4ea49452`。
- v2 fingerprint：`4cd93d6a24e5493f553496e6c256ac4e8273c2a0032dda410079500572bc1d98`。
- 归档 records SHA-256：`87364154baa2cea566a6f88f6b9ae90188ef560eb9a75b3281f63d00ec4d5d69`。

版本的精确 before/after span、全部快照 SHA 与重评字段见同名 JSON。下一次真实对照必须锁定 v2 fingerprint，三组共享同一版标注，不能将 v1 与 v2 的分数当作模型前后提升。

## 离线验收

`tests/test_evidence_revision.py`：9 项通过，0 失败，0 错误；在 `blocked_network()` 下执行。含真实归档短引用、必要条件遗漏、伪造引文、loads 支持链、v1/原始结果哈希不变。没有新增模型调用。
