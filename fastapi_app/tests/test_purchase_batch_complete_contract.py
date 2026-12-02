"""采购批量完成端点的响应契约（2026-12-02 审计 H-1）。

前端曾读一个后端从不返回的 ``completed_count``，把部分失败报成全部成功。
本测试钉死 OpenAPI 契约：响应必须声明 completed / failed_ids / errors。
"""
from fastapi_app.main import app


def test_batch_complete_openapi_declares_contract():
    spec = app.openapi()
    path = next(
        p for p in spec['paths']
        if p.endswith('/purchase-center/orders/batch-complete')
    )
    ref = spec['paths'][path]['post']['responses']['200']['content']['application/json']['schema']['$ref']
    schema_name = ref.rsplit('/', 1)[-1]
    props = set(spec['components']['schemas'][schema_name]['properties'])

    assert {'success', 'completed', 'failed_ids', 'errors'} <= props, (
        f'{path} 的 200 响应未声明完整字段：{sorted(props)}'
    )
