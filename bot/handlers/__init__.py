from aiogram import F, Router

from bot.handlers import admin, group, guest, partner

_root: Router | None = None


def build_router(owner_ids: frozenset[int]) -> Router:
    """Роутеры модульные, поэтому собираем их один раз на процесс."""
    global _root
    if _root is not None:
        return _root
    root = Router(name="root")
    admin.router.message.filter(F.chat.type == "private", F.from_user.id.in_(owner_ids))
    admin.router.callback_query.filter(F.from_user.id.in_(owner_ids), F.data.startswith("o:"))
    for r in (admin.router, group.router, partner.router, guest.router):
        root.include_router(r)
    _root = root
    return root
