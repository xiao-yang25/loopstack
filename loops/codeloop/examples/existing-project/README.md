# 接手已有项目，定位重复投递

[English example](#retry-example) · [简体中文](#已有材料)

一个 RPC 客户端超时后重试。看板显示两次发送，业务方报告同一请求扣减了两次库存。先查清楚哪一层发生了重复。

下面是一个虚构仓库的最小材料。可把材料和提示一起发给 Agent 做只读分析，也可将路径换成自己项目的实际入口。

## 已有材料

- `docs/retry.md` 约定同一业务请求重试时保留请求 ID。服务端在同一租户内按请求 ID 去重。
- `client/send.py` 中，`new_id()` 每次产生不同的 ID。调用方传入的 payload 在重试期间不变。
- `tests/test_retry.py` 只检查超时后第二次调用能成功。

```python
def send(payload):
    try:
        return rpc(new_id(), payload)
    except TimeoutError:
        return rpc(new_id(), payload)
```

## 发给 Agent

```text
只读分析给定材料，指出代码与契约冲突的位置。
区分已能证明的客户端问题和仍需服务端证据的业务后果。
给出不依赖网络的最小复现方法。先不改实现，不调整仓库结构。
```

## 如何核对回答

两次调用分别生成 ID。如果两次调用都到达服务端，即使服务端完全遵守去重契约，也会看到两个不同的请求。是否真的扣减两次，还要核对同一笔业务的两条提交记录。

在已有测试里用替身记录每次调用的 ID，让第一次调用在模拟服务端提交后抛出超时，第二次返回成功。按下面的判据比较结果。

| 观察点 | 原实现 | 修复后应满足 |
| --- | --- | --- |
| 调用次数 | 2 | 2 |
| 两次发送的 ID | 不同 | 相同 |
| 返回结果 | 第二次成功 | 第二次成功 |

获得修复授权后，将 ID 的生成移到首次调用之前，复用同一个值。再用两次独立业务调用确认 ID 仍然不同。已有测试入口可以承载这些断言，无需新建测试框架。

若换会话继续，直接引用原任务中的上述结论。缺少记录时再用[交接模板](../../templates/handoff.md)，把「真实库存提交次数待核对」留给下一位执行者。

## Retry example

Copy the block below into a new session.

- **From a checkout**, open the LoopStack repository root in your host. For Antigravity, change `adapters/codex/` to `adapters/antigravity/` on the first line.
- **After installation**, omit the first line if your host already loaded CodeLoop. Otherwise, replace the path with the [full path to the installed adapter](../../README.md#investigate-a-bug-in-your-own-project).

```text
Follow loops/codeloop/adapters/codex/AGENTS.md.
Reply in English. Use only the fictional case below as evidence.
Do not edit files, run the code, or contact external services.

The client logged two attempts for one order. The warehouse team reports that
stock was deducted twice. Retries must keep the original request ID.
The server deduplicates requests by ID within a tenant. Each call to new_id()
returns a different ID. The payload stays the same. The only test checks that
the retry succeeds.

def send(payload):
    try:
        return rpc(new_id(), payload)
    except TimeoutError:
        return rpc(new_id(), payload)

Where does the code break the contract? What would you need from the server
to confirm the reported inventory change? Describe a minimal offline test.
```

### Check the answer

The client generates a fresh ID on each attempt. If both sends reach the server, even correct deduplication treats them as separate requests. To confirm a double decrement, look for two committed inventory changes tied to the same order and tenant.

For an offline test, replace `rpc` with a fake that records every request ID and deducts one unit of stock only the first time it sees each ID. On the first call, deduct the unit and then raise `TimeoutError` to simulate a lost response. On the retry, apply the same ID check and return success.

| Observation | Original client | Corrected client |
| --- | --- | --- |
| Calls to `rpc` | 2 | 2 |
| Request IDs | Different | Identical |
| Units deducted by the fake | 2 | 1 |
| Result | Retry succeeds | Retry succeeds |

The existing success check passes in both cases. Comparing the IDs catches the bug. Once a fix is authorized, generate the ID before the first call and reuse it for the retry. Check that two separate orders still get different IDs.
