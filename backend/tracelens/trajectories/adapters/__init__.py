"""Source adapters installed as *_adapter.py modules."""


class ImportExpansionLimit(ValueError):
    """Expanded data exceeds the shared import budget."""

    label = "轨迹"

    def __init__(self, limit):
        mib = limit / (1024 * 1024)
        super().__init__(f"{self.label} 导入数据超过容量上限（{mib:g} MiB），可减少同批文件或调整服务端导入上限。")
