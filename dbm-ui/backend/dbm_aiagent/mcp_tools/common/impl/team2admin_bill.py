# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-DB管理系统(BlueKing-BK-DBM) available.
Copyright (C) 2017-2023 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from typing import Any, Dict, List, Optional, Type

from rest_framework import serializers

from backend.dbm_aiagent.mcp_tools.exceptions import DBMMcpTicketTypeNotAllowedException
from backend.ticket.builders import BuilderFactory
from backend.ticket.constants import TicketType
from backend.ticket.contexts import TicketContext
from backend.ticket.models import Ticket

# team2admin-mcp 通用建单白名单。后续扩展只往这里追加 ticket_type。
TEAM2ADMIN_ALLOWED_TICKET_TYPES = frozenset(
    {
        TicketType.REDIS_CLUSTER_APPLY.value,
        TicketType.REDIS_SCALE_UPDOWN.value,
        TicketType.REDIS_KEYSTAT.value,
    }
)


def assert_ticket_type_allowed(ticket_type: str) -> None:
    if ticket_type not in TEAM2ADMIN_ALLOWED_TICKET_TYPES:
        raise DBMMcpTicketTypeNotAllowedException(ticket_type=ticket_type)


def _field_type_name(field: serializers.Field) -> str:
    if isinstance(field, serializers.ListSerializer):
        child = field.child
        if isinstance(child, serializers.Serializer):
            return f"list[{child.__class__.__name__}]"
        return f"list[{_field_type_name(child)}]"
    if isinstance(field, serializers.Serializer):
        return field.__class__.__name__
    if isinstance(field, serializers.ListField):
        return f"list[{_field_type_name(field.child)}]"
    return field.__class__.__name__.replace("Field", "").lower() or field.__class__.__name__


def _describe_field(name: str, field: serializers.Field) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "name": name,
        "type": _field_type_name(field),
        "required": bool(getattr(field, "required", True)),
        "help_text": str(getattr(field, "help_text", "") or ""),
        "allow_null": bool(getattr(field, "allow_null", False)),
    }
    if getattr(field, "default", serializers.empty) is not serializers.empty:
        default = field.default
        if callable(default):
            info["default"] = "<callable>"
        else:
            info["default"] = default
    if isinstance(field, serializers.ChoiceField):
        info["choices"] = (
            [c[0] for c in field.choices.items()] if isinstance(field.choices, dict) else [c[0] for c in field.choices]
        )
    if isinstance(field, serializers.ListSerializer) and isinstance(field.child, serializers.Serializer):
        info["children"] = _describe_serializer(field.child.__class__)
    elif isinstance(field, serializers.Serializer):
        info["children"] = _describe_serializer(field.__class__)
    elif isinstance(field, serializers.ListField) and isinstance(field.child, serializers.Serializer):
        info["children"] = _describe_serializer(field.child.__class__)
    return info


def _describe_serializer(serializer_cls: Type[serializers.Serializer]) -> List[Dict[str, Any]]:
    instance = serializer_cls()
    return [_describe_field(name, field) for name, field in instance.fields.items()]


def describe_bill_schema(ticket_type: str) -> Dict[str, Any]:
    """Return field schema for one whitelisted ticket type (details serializer)."""
    assert_ticket_type_allowed(ticket_type)
    detail_slz = BuilderFactory.get_serializer(ticket_type)
    return {
        "ticket_type": ticket_type,
        "ticket_type_display": TicketType.get_choice_label(ticket_type),
        "details_fields": [_describe_field(name, field) for name, field in detail_slz.fields.items()],
    }


def submit_bill(
    *,
    ticket_type: str,
    bk_biz_id: int,
    creator: str,
    details: dict,
    remark: str = "",
    helpers: Optional[List[str]] = None,
    request: Any = None,
) -> Dict[str, Any]:
    """Validate details with official ticket serializer, then create ticket."""
    assert_ticket_type_allowed(ticket_type)
    detail_slz_cls = BuilderFactory.get_serializer(ticket_type).__class__
    slz_context: Dict[str, Any] = {
        "ticket_type": ticket_type,
        "bk_biz_id": bk_biz_id,
        "ticket_ctx": TicketContext(),
    }
    if request is not None:
        slz_context["request"] = request
    detail_slz = detail_slz_cls(data=details, context=slz_context)
    detail_slz.is_valid(raise_exception=True)

    ticket = Ticket.create_ticket(
        ticket_type=ticket_type,
        creator=creator,
        bk_biz_id=bk_biz_id,
        remark=remark or "",
        details=detail_slz.validated_data,
        helpers=helpers or [],
    )
    return {"bill_id": ticket.pk, "bill_url": ticket.url}
