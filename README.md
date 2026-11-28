# 资源终止符与级联删除保护庭

离线模拟 Kubernetes 风格资源删除，使用 Python 3.11+ 标准库与 SQLite，不连接真实集群。项目按资源 UID 而非名称冻结所有权图；终止符责任绑定控制器代际；前台、后台级联和共享子资源的孤儿收容分别留下可重放证据。

```sh
python -m deletecourt demo --db demo.sqlite
python -m deletecourt replay --db demo.sqlite
python -m unittest discover -s tests -v
```

三个独立入口 `graph`、`finalizer`、`cascade` 各有正常和失败 JSON fixture；跨模块样例复用同一新数据库并按上述顺序运行。重复同一事件正文返回既有决定，同 ID 改正文拒绝。前台父资源须等冻结图中的子资源实际删除或被其他现役所有者认领；后台删除也必须记录存活子资源的接管责任。外部清理失败可按稳定动作键重试；旧控制器的迟到完成回执不能释放新控制器终止符。

成对暂存单：`scratch-pair-open` 在两台清理工作站的小盘（每盘至多 12 格、至多 5 条记录）上登记配对票；`scratch-pair-stage` 逐侧从当前物理空格取得真实独占占位，两侧齐备前不出具任何可接续回执；`scratch-continue` 凭已签发映射实读记录。无翻译固件合同签发一份共用相对偏移表（最多两段、前两项同段），各站自选基址；独立映射合同每站各发一份冻结表，持外站映射调用被拒绝。重试识别已备占位，不重复领取也不释放他务空间；已签发映射与实际位置一并保留。样例见 `fixtures/scratch_pair.json`，对照见 `tests/test_scratch_pair.py`。
