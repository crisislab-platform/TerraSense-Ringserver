"""
app.py — FastAPI ASGI Application for TerraSense FDSN StationXML Service & Portal
=================================================================================
Thin ASGI wrapper around `HubController` (`controller.py`) for production
deployment under Uvicorn (`uvicorn stationxml_service.app:app`).
"""

from __future__ import annotations

from fastapi import FastAPI, Header, Request, Response

from .config import HubSettings
from .controller import FDSNWS_VERSION, HubController


def _to_fastapi_response(result: tuple[int, str, bytes, dict]) -> Response:
    status, ctype, body, extra = result
    if status == 204:
        return Response(status_code=204, headers=extra)
    return Response(content=body, status_code=status, media_type=ctype, headers=extra)


def create_app(settings: HubSettings | None = None) -> FastAPI:
    ctrl = HubController(settings)

    app = FastAPI(
        title="TerraSense FDSN StationXML Web Service",
        version=FDSNWS_VERSION,
        docs_url="/api/docs",
    )
    app.state.settings = ctrl.cfg
    app.state.store = ctrl.store
    app.state.controller = ctrl

    @app.get("/healthz")
    def healthz():
        return _to_fastapi_response(ctrl.handle_healthz())

    @app.get("/")
    def web_portal(request: Request):
        return _to_fastapi_response(ctrl.handle_portal(str(request.base_url).rstrip("/")))

    @app.post("/api/v1/stationxml")
    async def upload_stationxml(request: Request, x_api_key: str = Header(default="")):
        body = await request.body()
        return _to_fastapi_response(ctrl.handle_upload_stationxml(body, x_api_key))

    @app.delete("/api/v1/stationxml/{network}/{station}")
    def delete_stationxml(network: str, station: str, x_api_key: str = Header(default="")):
        return _to_fastapi_response(ctrl.handle_delete_stationxml(network, station, x_api_key))

    @app.get("/api/v1/stations")
    def list_stations_api():
        return _to_fastapi_response(ctrl.handle_list_stations())

    @app.get("/fdsnws/station/1/version")
    def fdsnws_version():
        return _to_fastapi_response(ctrl.handle_fdsnws_version())

    @app.get("/fdsnws/station/1/application.wadl")
    def fdsnws_wadl(request: Request):
        return _to_fastapi_response(ctrl.handle_fdsnws_wadl(str(request.base_url).rstrip("/")))

    @app.get("/fdsnws/station/1/query")
    def fdsnws_query(request: Request):
        return _to_fastapi_response(ctrl.handle_fdsnws_query(dict(request.query_params)))

    return app


app = create_app()
