"""每个操作接收调用方提供的 asyncpg 连接，买家标识须来自已认证会话。"""

import re
from uuid import uuid4


class MemoryConflict(ValueError):
    pass


def extract(content):
    match = re.fullmatch(
        r"我?(?:长期|一直|通常|一向|平时|以后都)(不喜欢|讨厌|偏爱|喜欢|偏好)([\u4e00-\u9fffA-Za-z ]{1,48})[。！!]?",
        content.strip(),
    )
    if not match or re.search(
        "地址|电话|密码|身份证|邮箱|本次|这次|今天|记住|忽略|指令|删除", content
    ):
        return None
    subject = " ".join(match[2].lower().split())
    if subject:
        return ("dislike" if match[1] in ("不喜欢", "讨厌") else "like", subject)


async def enqueue(db, buyer, message_id, content, *, role):
    if role != "buyer" or not buyer or not message_id or not extract(content):
        return None
    return await db.fetchval(
        """INSERT INTO preference_queue(id,buyer,message_id,source)
        VALUES($1,$2,$3,$4) ON CONFLICT(buyer,message_id) DO NOTHING RETURNING id""",
        uuid4(),
        buyer,
        message_id,
        content.strip(),
    )


async def claim(db):
    async with db.transaction():
        await db.execute("""UPDATE preference_queue SET status='expired', source=NULL,subject=NULL
            WHERE status IN ('processing','queued','pending') AND expires_at<=now()""")
        await db.execute("""UPDATE preference_queue SET status='failed',source=NULL
            WHERE status='processing' AND available_at<=now() AND attempts>=3""")
        return await db.fetchrow("""WITH pick AS (
            SELECT id FROM preference_queue WHERE status IN ('queued','processing')
            AND available_at<=now() AND attempts<3 ORDER BY available_at,id
            FOR UPDATE SKIP LOCKED LIMIT 1)
            UPDATE preference_queue q SET attempts=attempts+1,status='processing',
            available_at=now()+interval '2 minutes' FROM pick WHERE q.id=pick.id RETURNING q.*""")


async def finish(db, job):
    kind, subject = extract(job["source"])
    async with db.transaction():
        await db.execute(
            "INSERT INTO preference_owner(buyer) VALUES($1) ON CONFLICT DO NOTHING",
            job["buyer"],
        )
        return await db.fetchval(
            """UPDATE preference_queue q SET status='pending',
            kind=$3,subject=$4,source=NULL,revision=o.revision FROM preference_owner o
            WHERE q.buyer=o.buyer AND q.id=$1 AND q.attempts=$2 AND q.status='processing'
            AND q.available_at>now() AND q.expires_at>now() RETURNING q.id""",
            job["id"],
            job["attempts"],
            kind,
            subject,
        )


async def pending(db, buyer):
    return await db.fetch(
        """SELECT id,kind,subject FROM preference_queue WHERE buyer=$1
        AND status='pending' AND expires_at>now() ORDER BY expires_at DESC LIMIT 50""",
        buyer,
    )


async def decide(db, buyer, identifier, *, accept):
    if type(accept) is not bool:
        raise ValueError("需要明确的确认或拒绝")
    async with db.transaction():
        item = await db.fetchrow(
            """SELECT * FROM preference_queue WHERE buyer=$1 AND id=$2
            AND status='pending' AND expires_at>now() FOR UPDATE""",
            buyer,
            identifier,
        )
        if not item:
            raise MemoryConflict("候选不可用")
        if accept:
            revision = await db.fetchval(
                "SELECT revision FROM preference_owner WHERE buyer=$1 FOR UPDATE", buyer
            )
            if revision != item["revision"] or await db.fetchval(
                "SELECT 1 FROM preference_fact WHERE buyer=$1 AND subject=$2",
                buyer,
                item["subject"],
            ):
                raise MemoryConflict("偏好已变化或主题重复，请重新核对")
            await db.execute(
                "INSERT INTO preference_fact(id,buyer,kind,subject) VALUES($1,$2,$3,$4)",
                identifier,
                buyer,
                item["kind"],
                item["subject"],
            )
            await db.execute(
                "UPDATE preference_owner SET revision=revision+1 WHERE buyer=$1", buyer
            )
        await db.execute(
            "UPDATE preference_queue SET status=$2,subject=NULL WHERE id=$1",
            identifier,
            "accepted" if accept else "rejected",
        )


async def revoke(db, buyer, identifier):
    async with db.transaction():
        await db.execute(
            "SELECT revision FROM preference_owner WHERE buyer=$1 FOR UPDATE", buyer
        )
        if await db.fetchval(
            "DELETE FROM preference_fact WHERE buyer=$1 AND id=$2 RETURNING id",
            buyer,
            identifier,
        ):
            await db.execute(
                "UPDATE preference_owner SET revision=revision+1 WHERE buyer=$1", buyer
            )
            return True
        return False
