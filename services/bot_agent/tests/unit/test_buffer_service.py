import os
import unittest
from unittest.mock import MagicMock, patch


os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("POSTGRES_URL", "postgresql://user:pass@localhost:5432/test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")
os.environ.setdefault("OPENAI_API_KEY", "")

from src.application import buffer_service
from src.application.buffer_service import BufferService, scoped_key
from src.application.project_context import ambito_proyecto
from src.core.config import settings
from src.domain.entities import Channel
from src.infrastructure.repositories import clientes_whatsapp_repo


def test_espera_por_proyecto_y_respaldo_global(monkeypatch):
    valores = {1: 3, 2: 15, 3: None}
    monkeypatch.setattr(settings, "MESSAGE_BUFFER_SECONDS", 7)

    def consultar(_sql, parametros):
        return {"buffer_segundos": valores[parametros[0]]}

    monkeypatch.setattr(clientes_whatsapp_repo, "consultar_uno", consultar)
    for proyecto, esperado in ((1, 3), (2, 15), (3, 7)):
        with ambito_proyecto(proyecto):
            assert clientes_whatsapp_repo.buffer_segundos_del_proyecto() == esperado


def test_solo_el_ultimo_mensaje_puede_drenar_el_lote(monkeypatch):
    # El script de módulo se registró antes de que el fixture cambiara el cliente.
    script = buffer_service.redis_client.register_script(buffer_service._DRAIN_IF_CURRENT_LUA)
    monkeypatch.setattr(buffer_service, "_drain_if_current", script)
    canal = Channel.WHATSAPP
    anterior = BufferService.add_message("cliente", "Hola", canal)
    actual = BufferService.add_message("cliente", "¿Hay citas?", canal)

    assert BufferService.drain_if_current("cliente", canal, anterior) is None
    assert BufferService.drain_if_current("cliente", canal, actual) == "Hola ¿Hay citas?"
    assert BufferService.drain_if_current("cliente", canal, actual) is None


class BufferServiceTests(unittest.TestCase):
    def test_get_and_clear_buffer_drains_atomically_with_the_scoped_key(self):
        # El drenado debe ser una sola operación atómica (lrange+del en Lua) para
        # que dos tareas de Celery concurrentes no procesen el mismo buffer dos
        # veces. Verificamos que se invoca el script con la clave correcta y que
        # se concatenan los mensajes drenados.
        with patch(
            "src.application.buffer_service._drain_buffer",
            return_value=["Hola", "buenas", "todo bien?"],
        ) as drain_mock:
            text = BufferService.get_and_clear_buffer("50688888888", Channel.WHATSAPP)

        self.assertEqual(text, "Hola buenas todo bien?")
        drain_mock.assert_called_once_with(keys=[scoped_key("buffer", Channel.WHATSAPP, "50688888888")])

    def test_get_and_clear_buffer_handles_empty_drain(self):
        with patch("src.application.buffer_service._drain_buffer", return_value=[]):
            self.assertEqual(BufferService.get_and_clear_buffer("50688888888", Channel.WHATSAPP), "")

        with patch("src.application.buffer_service._drain_buffer", return_value=None):
            self.assertEqual(BufferService.get_and_clear_buffer("50688888888", Channel.WHATSAPP), "")

    def test_add_message_returns_sequence_number(self):
        pipe = MagicMock()
        pipe.execute.return_value = [1, 3, True, True]  # rpush, incr, expire, expire
        with patch("src.application.buffer_service.redis_client.pipeline", return_value=pipe):
            seq = BufferService.add_message("50688888888", "Hola", Channel.WHATSAPP)

        self.assertEqual(seq, 3)
        pipe.rpush.assert_called_once_with(scoped_key("buffer", Channel.WHATSAPP, "50688888888"), "Hola")
        pipe.incr.assert_called_once_with(scoped_key("buffer_seq", Channel.WHATSAPP, "50688888888"))

    def test_drain_if_current_returns_text_when_sequence_matches(self):
        with patch(
            "src.application.buffer_service._drain_if_current",
            return_value=["Hola", "buenas"],
        ) as drain_mock:
            text = BufferService.drain_if_current("50688888888", Channel.WHATSAPP, 3)

        self.assertEqual(text, "Hola buenas")
        drain_mock.assert_called_once_with(
            keys=[
                scoped_key("buffer", Channel.WHATSAPP, "50688888888"),
                scoped_key("buffer_seq", Channel.WHATSAPP, "50688888888"),
            ],
            args=["3"],
        )

    def test_el_turno_separa_los_mensajes_nuevos_del_texto_citado(self):
        citado = (
            "Mensaje actual:\nHola\n\n"
            "[Mensaje citado por el cliente; úselo solo como contexto]:\n"
            "Para las personas que tienen el teórico viejo"
        )
        mensajes = [
            citado,
            "¿Cuánto cuesta el alquiler de moto?",
            "¿Me puede mandar la publicación?",
        ]
        esperado = (
            f"[Mensaje nuevo 1 del cliente]\n{citado}\n\n"
            "[Mensaje nuevo 2 del cliente]\n¿Cuánto cuesta el alquiler de moto?\n\n"
            "[Mensaje nuevo 3 del cliente]\n¿Me puede mandar la publicación?"
        )
        with patch("src.application.buffer_service._drain_if_current", return_value=mensajes), patch(
            "src.application.buffer_service._drain_buffer", return_value=mensajes
        ):
            self.assertEqual(BufferService.drain_if_current("506", Channel.WHATSAPP, 3), esperado)
            self.assertEqual(BufferService.get_and_clear_buffer("506", Channel.WHATSAPP), esperado)

    def test_has_pending_true_when_buffer_key_exists(self):
        with patch("src.application.buffer_service.redis_client.exists", return_value=1) as exists_mock:
            self.assertTrue(BufferService.has_pending("50688888888", Channel.WHATSAPP))
        exists_mock.assert_called_once_with(scoped_key("buffer", Channel.WHATSAPP, "50688888888"))

    def test_has_pending_false_when_buffer_key_absent(self):
        with patch("src.application.buffer_service.redis_client.exists", return_value=0):
            self.assertFalse(BufferService.has_pending("50688888888", Channel.WHATSAPP))

    def test_drain_if_current_returns_none_when_task_is_stale(self):
        # Llegó un mensaje más nuevo: el script Lua devuelve nil y la tarea
        # obsoleta no debe procesar nada.
        with patch("src.application.buffer_service._drain_if_current", return_value=None):
            self.assertIsNone(BufferService.drain_if_current("50688888888", Channel.WHATSAPP, 2))


if __name__ == "__main__":
    unittest.main()
