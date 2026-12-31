# -*- coding: utf-8 -*-
from rest_framework.response import Response

from backend.flow.engine.controller.base import BaseController
from backend.flow.views.base import FlowTestView
from backend.utils.basic import generate_root_id


class ExecHostApplySceneApiView(FlowTestView):
    @staticmethod
    def post(request):
        root_id = generate_root_id()
        BaseController(root_id=root_id, ticket_data=request.data).exec_host_apply()
        return Response({"root_id": root_id})


class ExecHostDestroySceneApiView(FlowTestView):
    @staticmethod
    def post(request):
        root_id = generate_root_id()
        BaseController(root_id=root_id, ticket_data=request.data).exec_host_destroy()
        return Response({"root_id": root_id})
