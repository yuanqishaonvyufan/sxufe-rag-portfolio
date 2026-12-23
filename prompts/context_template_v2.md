# 单轮输入 context v2.0.0

以下是 JSON 数据。question 是用户问题，required_aspects 是调用方已明确要求逐项核对的维度，evidence 是本轮可引用来源。text 和 table_layout 是原始正文的保存文本。其余来源字段用于核对范围和时效，不能作为原文 anchor。null 表示未确认。

$payload
