# meta developer: @heroku_userbot
# requires: telethon

import asyncio
import logging
import re
from typing import Optional

from telethon import types
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.messages import GetDiscussionMessageRequest

from .. import loader, utils

logger = logging.getLogger(__name__)


@loader.tds
class AutoGiveawayMod(loader.Module):
    """Мгновенное участие в розыгрышах: клик по кнопкам и комментарии (только бесплатные чаты)"""

    strings = {
        "name": "AutoGiveaway",
        "enabled": "✅ <b>AutoGiveaway включён.</b>",
        "disabled": "⛔️ <b>AutoGiveaway выключен.</b>",
        "status": (
            "🎁 <b>Статус AutoGiveaway</b>\n\n"
            "• Состояние: <b>{state}</b>\n"
            "• Автоклик кнопок: <b>{click}</b>\n"
            "• Автокомментарии: <b>{comment}</b>\n"
            "• Нажато кнопок: <b>{clicks}</b>\n"
            "• Отправлено комментариев: <b>{comments}</b>\n"
            "• Пропущено платных чатов: <b>{paid_skipped}</b>"
        ),
        "test_usage": "ℹ️ Укажите текст поста: <code>.agtest текст поста</code>",
        "test_match": "🎯 <b>Будет отправлено в комментарии:</b> <code>{phrase}</code>",
        "test_no_match": "❌ Триггер розыгрыша в этом тексте не обнаружен.",
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "enabled",
                True,
                "Включить/выключить модуль",
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "auto_click",
                True,
                "Автоматически нажимать кнопки участия",
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "auto_comment",
                True,
                "Автоматически писать в комментарии к постам-розыгрышам",
                validator=loader.validators.Boolean(),
            ),
            loader.ConfigValue(
                "button_keywords",
                [
                    "учавствовать",
                    "участвовать",
                    "я в деле",
                    "принять участие",
                    "учавствую",
                    "участвую",
                    "участие",
                ],
                "Ключевые слова на кнопках (без учёта регистра и эмодзи)",
                validator=loader.validators.Series(
                    validator=loader.validators.String()
                ),
            ),
            loader.ConfigValue(
                "default_comment",
                "Первый",
                "Текст комментария, если в посте не указана конкретная фраза",
                validator=loader.validators.String(),
            ),
            loader.ConfigValue(
                "delay",
                0.0,
                "Задержка перед кликом/комментарием в секундах (0 = мгновенно)",
                validator=loader.validators.Float(minimum=0.0),
            ),
            loader.ConfigValue(
                "whitelist_chats",
                [],
                "Список ID чатов/каналов (если не пуст — работает только в них)",
                validator=loader.validators.Series(
                    validator=loader.validators.Integer()
                ),
            ),
            loader.ConfigValue(
                "blacklist_chats",
                [],
                "Список ID чатов/каналов, которые нужно игнорировать",
                validator=loader.validators.Series(
                    validator=loader.validators.Integer()
                ),
            ),
        )
        self._processed: set[tuple[int, int]] = set()
        self._stats = {"clicks": 0, "comments": 0, "paid_skipped": 0}

    async def client_ready(self, client, db):
        self._client = client
        self._db = db

    def _remember(self, chat_id: int, msg_id: int) -> bool:
        key = (chat_id, msg_id)
        if key in self._processed:
            return False
        if len(self._processed) > 5000:
            self._processed.clear()
        self._processed.add(key)
        return True

    @staticmethod
    def _normalize_btn(text: str) -> str:
        # Убираем лишние пробелы и приводим к нижнему регистру, эмодзи не мешают поиску подстроки
        return re.sub(r"\s+", " ", (text or "").lower()).strip()

    @staticmethod
    def extract_comment_text(raw_text: str, default_text: str) -> Optional[str]:
        """Анализирует текст поста и определяет, нужно ли писать в комментарии и что именно."""
        if not raw_text:
            return None

        text = re.sub(r"\s+", " ", raw_text).strip()
        lower = text.lower()

        # Проверяем, что пост действительно про "кто первый напишет / первому / напишет: ..."
        has_first_trigger = bool(
            re.search(
                r"(?:кто\s+первый|первый\s+кто|первому|кто\s+напишет\s*:)",
                lower,
            )
        )
        has_action_or_prize = bool(
            re.search(
                r"(?:напишет|пиши|коммент|получит|мишк|медвед|подарок|приз|звезд|stars|🐻|🎁|💎)",
                lower,
            )
        )
        if not (has_first_trigger and has_action_or_prize):
            return None

        # 1. Ищем точную фразу в кавычках или скобках
        quote_patterns = [
            r"«([^»]{1,150})»",
            r"\"([^\"]{1,150})\"",
            r"“([^”]{1,150})”",
            r"`([^`]{1,150})`",
            r"\(([^)]{1,150})\)",
        ]
        for pattern in quote_patterns:
            m = re.search(pattern, text)
            if m:
                candidate = m.group(1).strip(" .,:;!?—-")
                if candidate and not AutoGiveawayMod._is_generic_filler(candidate):
                    return candidate

        # 2. Ищем фразу без кавычек между "напишет ..." и "получит / сразу / конец"
        m = re.search(
            r"(?:напишет|пиши)\s*:?\s*(.+?)(?=\s*(?:тот\s+)?(?:получит|забер[её]т|выиграет|сразу|👉|🎁|🐻)|$)",
            text,
            flags=re.IGNORECASE,
        )
        if m:
            phrase = m.group(1).strip(" .,:;!?—-")
            # Убираем вводные слова о месте ("под этим постом", "сюда", "в комментарии")
            phrase = re.sub(
                r"^(?:под\s+этим\s+постом|под\s+постом|в\s+комментари(?:и|ях|й)|в\s+комменты|сюда|тут|здесь|слово|фразу|текст|сообщение)\s+",
                "",
                phrase,
                flags=re.IGNORECASE,
            ).strip(" .,:;!?—-")
            # Повторно чистим, если было два вводных подряд (например: "сюда в комментарии ...")
            phrase = re.sub(
                r"^(?:под\s+этим\s+постом|под\s+постом|в\s+комментари(?:и|ях|й)|в\s+комменты|сюда|тут|здесь|слово|фразу|текст|сообщение)\s*$",
                "",
                phrase,
                flags=re.IGNORECASE,
            ).strip(" .,:;!?—-")

            if phrase and not AutoGiveawayMod._is_generic_filler(phrase):
                return phrase

        return default_text or "Первый"

    @staticmethod
    def _is_generic_filler(phrase: str) -> bool:
        p = phrase.lower().strip(" .,:;!?—-")
        generic = {
            "что то",
            "что-то",
            "что нибудь",
            "что-нибудь",
            "любое слово",
            "любой комментарий",
            "любой коммент",
            "комментарий",
            "коммент",
            "слово",
            "текст",
            "сообщение",
            "...",
            "…",
        }
        return p in generic or len(p) == 0

    async def _is_chat_free(self, chat_entity) -> bool:
        """
        Обязательная проверка, что отправка сообщений в чат бесплатная
        (не включены платные сообщения за Telegram Stars).
        """
        try:
            # Быстрая проверка по объекту чата
            stars_attr = getattr(chat_entity, "send_paid_messages_stars", None)
            if stars_attr is not None and stars_attr > 0:
                # Проверяем через GetFullChannelRequest — возможно, наш аккаунт в исключениях (0)
                full = await self._client(GetFullChannelRequest(chat_entity))
                full_stars = getattr(
                    getattr(full, "full_chat", None),
                    "send_paid_messages_stars",
                    None,
                )
                if full_stars is None or full_stars > 0:
                    return False
                return True

            # Дополнительная проверка через GetFullChannelRequest для надёжности
            if isinstance(chat_entity, types.Channel):
                full = await self._client(GetFullChannelRequest(chat_entity))
                full_stars = getattr(
                    getattr(full, "full_chat", None),
                    "send_paid_messages_stars",
                    None,
                )
                if full_stars is not None and full_stars > 0:
                    return False
        except Exception as exc:
            logger.warning(f"[AutoGiveaway] Не удалось проверить платность чата: {exc}")
            return False
        return True

    async def _try_click_buttons(self, message) -> bool:
        if not message.buttons:
            return False

        keywords = [
            kw.lower().strip()
            for kw in (self.config["button_keywords"] or [])
            if kw and kw.strip()
        ]
        if not keywords:
            return False

        for row in message.buttons:
            for btn in row:
                btn_text = self._normalize_btn(getattr(btn, "text", ""))
                if not btn_text:
                    continue
                if any(kw in btn_text for kw in keywords):
                    # Кликаем только по callback-кнопкам (не по внешним URL-ссылкам)
                    raw_btn = getattr(btn, "button", None)
                    if isinstance(raw_btn, types.KeyboardButtonUrl):
                        continue
                    try:
                        if self.config["delay"] > 0:
                            await asyncio.sleep(self.config["delay"])
                        await btn.click()
                        self._stats["clicks"] += 1
                        logger.info(
                            f"[AutoGiveaway] Нажата кнопка '{btn.text}' в чате {utils.get_chat_id(message)}"
                        )
                        return True
                    except Exception as exc:
                        logger.warning(
                            f"[AutoGiveaway] Ошибка при клике по кнопке '{btn.text}': {exc}"
                        )
        return False

    async def _try_comment(self, message) -> bool:
        # Обязательно пишем только в комментарии к постам канала
        if not (getattr(message, "post", False) or message.is_channel):
            return False
        if message.is_group and not getattr(message, "post", False):
            return False

        text = message.raw_text or message.message or ""
        phrase = self.extract_comment_text(text, self.config["default_comment"])
        if not phrase:
            return False

        try:
            channel = await message.get_input_chat()
            disc = await self._client(
                GetDiscussionMessageRequest(peer=channel, msg_id=message.id)
            )
        except Exception:
            # У поста нет привязанных комментариев
            return False

        if not disc or not getattr(disc, "messages", None):
            return False

        disc_msg = disc.messages[0]
        disc_chat = None
        for ch in getattr(disc, "chats", []):
            if ch.id == getattr(disc_msg.peer_id, "channel_id", None):
                disc_chat = ch
                break

        if disc_chat is None:
            return False

        # Обязательная проверка на бесплатность отправки сообщений
        is_free = await self._is_chat_free(disc_chat)
        if not is_free:
            self._stats["paid_skipped"] += 1
            logger.info(
                f"[AutoGiveaway] Чат {disc_chat.id} требует оплату Stars за сообщения — пропущено."
            )
            return False

        try:
            if self.config["delay"] > 0:
                await asyncio.sleep(self.config["delay"])
            await self._client.send_message(
                disc_chat,
                phrase,
                reply_to=disc_msg.id,
            )
            self._stats["comments"] += 1
            logger.info(
                f"[AutoGiveaway] Отправлен комментарий '{phrase}' в чат {disc_chat.id}"
            )
            return True
        except Exception as exc:
            logger.warning(f"[AutoGiveaway] Ошибка при отправке комментария: {exc}")
            return False

    @loader.watcher("in")
    async def watcher(self, message):
        if not self.config["enabled"]:
            return
        if not message or getattr(message, "out", False):
            return

        chat_id = utils.get_chat_id(message)
        whitelist = self.config["whitelist_chats"] or []
        blacklist = self.config["blacklist_chats"] or []

        if whitelist and chat_id not in whitelist:
            return
        if chat_id in blacklist:
            return

        if not self._remember(chat_id, message.id):
            return

        if self.config["auto_click"]:
            await self._try_click_buttons(message)

        if self.config["auto_comment"]:
            await self._try_comment(message)

    @loader.command()
    async def agtoggle(self, message):
        """Включить или выключить AutoGiveaway"""
        new_val = not self.config["enabled"]
        self.config["enabled"] = new_val
        await utils.answer(
            message,
            self.strings["enabled"] if new_val else self.strings["disabled"],
        )

    @loader.command()
    async def agstatus(self, message):
        """Показать статистику и настройки AutoGiveaway"""
        await utils.answer(
            message,
            self.strings["status"].format(
                state="Включён" if self.config["enabled"] else "Выключен",
                click="Да" if self.config["auto_click"] else "Нет",
                comment="Да" if self.config["auto_comment"] else "Нет",
                clicks=self._stats["clicks"],
                comments=self._stats["comments"],
                paid_skipped=self._stats["paid_skipped"],
            ),
        )

    @loader.command()
    async def agtest(self, message):
        """Проверить, какую фразу выберет модуль для текста поста"""
        args = utils.get_args_raw(message)
        if not args:
            await utils.answer(message, self.strings["test_usage"])
            return
        phrase = self.extract_comment_text(args, self.config["default_comment"])
        if phrase:
            await utils.answer(
                message,
                self.strings["test_match"].format(phrase=utils.escape_html(phrase)),
            )
        else:
            await utils.answer(message, self.strings["test_no_match"])
