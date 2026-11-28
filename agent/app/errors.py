class ModelError(Exception):
    """模型调用失败。对外只表现成笼统错误。"""


class ThinkingEnabledError(ModelError):
    """思考模式没有关掉。本轮必须失败，不能带着思考结果继续。"""
