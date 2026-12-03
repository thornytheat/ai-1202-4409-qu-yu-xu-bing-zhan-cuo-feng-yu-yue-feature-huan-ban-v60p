> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 区域蓄冰站错峰预约特征换版

园区冷站经理提交蓄冰站错峰放冷预约，服务返回兼容单位换版的供冷预约时段。每条建议带有效版本、检索来源和观测状态。已列入检修的放冷阀和铭牌容量过小的站点剔除。

## 本地运行

```sh
export PYTHONPATH=src
python3 -m icebank demo
python3 -m icebank demo --dirty
python3 -m unittest
pytest -q
```

`demo --dirty` 使用独立的临时库，先查询登记册，再签发含错误行的增量、变更限制与观测值，最后展示变化前后的结果与拒绝原因。

## 查询与发布

```sh
python3 -m icebank seed
python3 -m icebank supply '移峰出冷' --request-id local-example
python3 -m icebank versions
python3 -m icebank experiment-report
python3 -m icebank load experiment configs/experiment-rollback.example.json
python3 -m icebank confirm confirm-request.json
python3 -m icebank fulfillment fulfillment-event.json
python3 -m icebank serve --seed
```

`--input` 可以读取由 `working_register.json` 的 `query` 对象另存的请求。`load` 接收登记、签发、恢复、词典、限制、观测和试验配置 JSON。请求可带 `experiment` 字段强制 `valley_first`（临近谷电排序）或 `margin_first`（裕量优先排序）；省略时按请求编号确定性分桶。回执 `details.routing` 给出实际采用的方案，`POST /api/supply/confirm` 判定回退期间在途预约加报负荷后旧建议是否仍可确认并把依据留在回执，`POST /api/supply/fulfillment` 接入晚到履约并按原回执方案归属，`GET /api/supply/experiment/report` 汇总去重展示与履约归属。

## Compose

```sh
docker compose up --build -d
curl -fsS http://127.0.0.1:18208/healthz
curl -fsS http://127.0.0.1:18208/routes
docker compose exec app python3 -m icebank demo --dirty
docker compose exec app python3 -m unittest
docker compose down
```

使用 `POST /api/supply` 提交查询，`GET /api/supply/receipt?request_id=…` 回读判断，`POST /api/supply/feedback` 记反馈。变更接口需要 `SEARCH_OPERATOR_KEY`。通过 `SEARCH_READER_KEYS` 配置可读取授权条目的身份。两项均由环境注入。查询与管理的字段字典见 [接口与运行数据](docs/SPEC.md)。
