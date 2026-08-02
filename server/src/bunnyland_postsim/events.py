"""Domain events emitted by the postal verbs and the courier consequence."""

from __future__ import annotations

from bunnyland.core.events import DomainEvent


class LetterWrittenEvent(DomainEvent):
    """A character wrote a letter (it now sits in their inventory)."""

    mail_id: str
    addressee_id: str


class MailPostedEvent(DomainEvent):
    """A character dropped mail into a mailbox, beginning its journey."""

    mail_id: str
    mailbox_id: str
    addressee_id: str
    is_parcel: bool = False
    is_care_package: bool = False


class MailDeliveredEvent(DomainEvent):
    """A courier delivered mail to its destination mailbox/room."""

    mail_id: str
    addressee_id: str
    room_id_delivered: str
    is_care_package: bool = False


class MailReturnedEvent(DomainEvent):
    """Undeliverable mail bounced back to its sender."""

    mail_id: str
    sender_id: str
    room_id_returned: str


class MailCheckedEvent(DomainEvent):
    """A character collected delivered mail addressed to them from a mailbox."""

    mailbox_id: str
    mail_ids: tuple[str, ...] = ()


class MailReadEvent(DomainEvent):
    """A recipient privately read the contents of one piece of mail."""

    mail_id: str
    subject: str
    body: str
    read_at_epoch: int
    sender_id: str | None = None


class MailUnpackedEvent(DomainEvent):
    """A recipient privately unpacked an attachment or legacy mail reward."""

    mail_id: str
    unpacked_at_epoch: int
    attachment_ids: tuple[str, ...] = ()


class MailRepliedEvent(DomainEvent):
    """A recipient privately created an addressed reply draft."""

    mail_id: str
    reply_id: str
    addressee_id: str
    replied_at_epoch: int


class GazettePublishedEvent(DomainEvent):
    """The gossip-sheet press published a new edition from the world's news."""

    gazette_id: str
    edition: int
    headline_count: int
    scandal: bool = False


class NoticePostedEvent(DomainEvent):
    """A character pinned a notice to a bulletin board."""

    notice_id: str
    board_id: str
    author_id: str


class BoardReadEvent(DomainEvent):
    """A character read a bulletin board (latest gossip-sheet edition + local notices)."""

    board_id: str
    edition: int = 0
    notice_count: int = 0


__all__ = [
    "BoardReadEvent",
    "GazettePublishedEvent",
    "LetterWrittenEvent",
    "MailCheckedEvent",
    "MailDeliveredEvent",
    "MailPostedEvent",
    "MailReadEvent",
    "MailRepliedEvent",
    "MailReturnedEvent",
    "MailUnpackedEvent",
    "NoticePostedEvent",
]
