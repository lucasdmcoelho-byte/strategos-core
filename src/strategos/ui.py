"""Local, dependency-free web interface for the STRATEGOS calculation core."""

from __future__ import annotations

import argparse
import json
from dataclasses import fields, is_dataclass
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any

from . import (
    CalculationError,
    Config,
    Costs,
    FixedProvision,
    ProjectedProvision,
    Scenario,
    by_capital,
    by_displacement,
    by_objective,
    by_quantity,
    by_risk,
)

_MAX_REQUEST_BYTES = 16_384
_PAGE = files("strategos").joinpath("ui.html").read_text(encoding="utf-8")
_MODES = {"quantity", "objective", "displacement", "risk", "capital"}


class UiInputError(ValueError):
    """A malformed request from the local interface."""


def _text(data: dict[str, Any], key: str, *, optional: bool = False) -> str | None:
    value = data.get(key)
    if value is None or value == "":
        if optional:
            return None
        raise UiInputError(f"Campo obrigatório ausente: {key}")
    if not isinstance(value, str):
        raise UiInputError(f"Campo deve ser texto: {key}")
    value = value.strip()
    if not value:
        if optional:
            return None
        raise UiInputError(f"Campo obrigatório ausente: {key}")
    return value


def _required_text(data: dict[str, Any], key: str) -> str:
    value = _text(data, key)
    assert value is not None
    return value


def _decimal(data: dict[str, Any], key: str, *, optional: bool = False) -> Decimal | None:
    value = _text(data, key, optional=optional)
    if value is None:
        return None
    if "," in value:
        if "." in value or value.count(",") != 1:
            raise UiInputError(f"Use um único separador decimal, sem separador de milhar: {key}")
        value = value.replace(",", ".")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise UiInputError(f"Valor decimal inválido: {key}") from exc
    if not number.is_finite():
        raise UiInputError(f"Valor deve ser finito: {key}")
    return number


def _required_decimal(data: dict[str, Any], key: str) -> Decimal:
    value = _decimal(data, key)
    assert value is not None
    return value


def _integer(data: dict[str, Any], key: str, *, optional: bool = False) -> int | None:
    value = _text(data, key, optional=optional)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError as exc:
        raise UiInputError(f"Valor inteiro inválido: {key}") from exc


def _required_integer(data: dict[str, Any], key: str) -> int:
    value = _integer(data, key)
    assert value is not None
    return value


def _provision(data: dict[str, Any]) -> FixedProvision | ProjectedProvision | None:
    kind = _required_text(data, "provision_type")
    if kind == "none":
        return None
    if kind == "fixed":
        return FixedProvision("interface-provision", _required_decimal(data, "provision_value"))
    if kind == "rate":
        percent = _required_decimal(data, "provision_percent")
        return ProjectedProvision("interface-provision", percent / Decimal(100))
    raise UiInputError("Tipo de provisão inválido")


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if is_dataclass(value):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value


def calculate_payload(payload: object) -> dict[str, Any]:
    """Validate a UI request, invoke the public calculation API, and serialize it."""
    if not isinstance(payload, dict):
        raise UiInputError("O corpo da solicitação deve ser um objeto JSON")
    data: dict[str, Any] = payload
    mode = _required_text(data, "mode")
    if mode not in _MODES:
        raise UiInputError("Modalidade de cálculo inválida")

    direction_text = _required_text(data, "direction")
    if direction_text not in {"buy", "sell"}:
        raise UiInputError("Direção deve ser compra ou venda")
    direction = 1 if direction_text == "buy" else -1

    config = Config(
        "interface-instrument",
        _required_integer(data, "lot"),
        _required_decimal(data, "tick"),
        _required_integer(data, "max_quantity"),
        _required_decimal(data, "max_price"),
    )
    costs = Costs(
        "interface-costs",
        _required_decimal(data, "fixed_cost"),
        _required_decimal(data, "bilateral_rate"),
    )
    scenario = Scenario(
        "interface-scenario",
        config,
        costs,
        direction,
        _required_decimal(data, "entry"),
        _required_decimal(data, "exit"),
    )
    provision = _provision(data)

    result: object
    if mode == "quantity":
        result = by_quantity(scenario, _required_integer(data, "quantity"))
    elif mode == "objective":
        result = by_objective(scenario, _required_decimal(data, "goal"), provision=provision)
    elif mode == "displacement":
        result = by_displacement(
            scenario,
            _required_integer(data, "quantity"),
            _required_decimal(data, "goal"),
            provision=provision,
        )
    elif mode == "risk":
        result = by_risk(
            scenario,
            adverse_exit=_decimal(data, "adverse_exit", optional=True),
            trade_budget=_decimal(data, "trade_budget", optional=True),
            daily_budget=_decimal(data, "daily_budget", optional=True),
        )
    else:
        result = by_capital(
            scenario,
            exposure_budget=_decimal(data, "exposure_budget", optional=True),
            margin_quantity_limit=_integer(data, "margin_quantity_limit", optional=True),
            liquidity_quantity_limit=_integer(data, "liquidity_quantity_limit", optional=True),
            adverse_exit=_decimal(data, "adverse_exit", optional=True),
            trade_budget=_decimal(data, "trade_budget", optional=True),
            daily_budget=_decimal(data, "daily_budget", optional=True),
            goal=_decimal(data, "goal", optional=True),
            selected_quantity=_integer(data, "selected_quantity", optional=True),
            provision=provision,
            adverse_entry=_decimal(data, "adverse_entry", optional=True),
            exposure_entry=_decimal(data, "exposure_entry", optional=True),
        )

    return {"ok": True, "mode": mode, "result": _json_value(result)}


def _handler() -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "STRATEGOS-Local"
        sys_version = ""

        def do_GET(self) -> None:
            if self.path not in {"/", "/index.html"}:
                self.send_error(404)
                return
            body = _PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'self'; "
                "frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path != "/api/calculate":
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self._send_json(415, {"ok": False, "error": "Envie application/json"})
                return
            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length) if raw_length is not None else -1
            except ValueError:
                length = -1
            if length < 0:
                self._send_json(400, {"ok": False, "error": "Content-Length inválido"})
                return
            if length > _MAX_REQUEST_BYTES:
                self._send_json(413, {"ok": False, "error": "Solicitação muito grande"})
                return
            try:
                payload = json.loads(self.rfile.read(length))
                response = calculate_payload(payload)
            except (json.JSONDecodeError, UiInputError) as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            except CalculationError as exc:
                self._send_json(
                    422,
                    {"ok": False, "error": str(exc), "code": exc.code},
                )
                return
            self._send_json(200, response)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

    return Handler


def serve(port: int = 8765) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), _handler())
    server.daemon_threads = True
    print(f"STRATEGOS local: http://127.0.0.1:{port} (Ctrl+C para encerrar)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Interface web local do STRATEGOS")
    parser.add_argument("--port", type=int, default=8765, help="porta local (padrão: 8765)")
    args = parser.parse_args()
    if not 0 < args.port < 65536:
        parser.error("--port deve estar entre 1 e 65535")
    serve(args.port)


if __name__ == "__main__":
    main()
