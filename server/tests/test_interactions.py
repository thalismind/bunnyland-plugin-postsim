from __future__ import annotations

from bunnyland.core import (
    CharacterComponent,
    ContainmentMode,
    Contains,
    HoldableComponent,
    IdentityComponent,
    PortableComponent,
    RoomComponent,
    WorldActor,
    contents,
    spawn_entity,
)
from bunnyland.core.commands import CommandCost, Lane, build_submitted_command
from bunnyland.core.ecs import parse_entity_id
from bunnyland.core.events import EventVisibility
from bunnyland.core.handlers import HandlerContext
from bunnyland.simpacks.colonysim.mechanics import ResourceStackComponent
from bunnyland.simpacks.gardensim.mechanics import ClaimMailHandler
from bunnyland.simpacks.gardensim.mechanics import MailComponent as GardenMailComponent
from conftest import execute_handler

from bunnyland_postsim import (
    LetterComponent,
    MailInteractionComponent,
    ReadMailHandler,
    ReplyMailHandler,
    UnpackMailHandler,
    spawn_letter,
    spawn_parcel,
)
from bunnyland_postsim.spatial import holder_of


def _room(world, title="Hall"):
    return spawn_entity(world, [RoomComponent(title=title)])


def _character(world, room, name):
    character = spawn_entity(
        world, [IdentityComponent(name=name, kind="character"), CharacterComponent()]
    )
    room.add_relationship(Contains(mode=ContainmentMode.ROOM_CONTENT), character.id)
    return character


def _cmd(character_id, command_type, **payload):
    return build_submitted_command(
        character_id=str(character_id),
        controller_id="ctrl",
        controller_generation=0,
        command_type=command_type,
        cost=CommandCost(action=1),
        lane=Lane.WORLD,
        payload=payload,
    )


def _ctx(actor, epoch=10):
    return HandlerContext(world=actor.world, epoch=epoch)


def _hold(holder, item):
    holder.add_relationship(Contains(mode=ContainmentMode.INVENTORY), item.id)


def _scenario():
    actor = WorldActor()
    room = _room(actor.world)
    sender = _character(actor.world, room, "Vin")
    reader = _character(actor.world, room, "Kell")
    letter = spawn_letter(
        actor.world,
        text="Meet me by the old oak.",
        sender_id=str(sender.id),
        addressee_id=str(reader.id),
    )
    _hold(reader, letter)
    return actor, room, sender, reader, letter


def _read(actor, reader, mail, *, epoch=10):
    return execute_handler(
        ReadMailHandler(), _ctx(actor, epoch), _cmd(reader.id, "read-mail", mail_id=str(mail.id))
    )


def test_read_mail_discloses_body_privately_and_initializes_old_mail_state():
    actor, _room_entity, sender, reader, generated = _scenario()
    reader.remove_relationship(Contains, generated.id)
    actor.world.remove(generated.id)
    old_mail = spawn_entity(
        actor.world,
        [
            IdentityComponent(name="old letter", kind="mail"),
            LetterComponent(
                text="A persisted secret.",
                sender_id=str(sender.id),
                addressee_id=str(reader.id),
            ),
        ],
    )
    _hold(reader, old_mail)

    result = _read(actor, reader, old_mail, epoch=17)

    assert result.ok
    event = result.events[0]
    assert event.visibility is EventVisibility.PRIVATE
    assert event.body == "A persisted secret."
    assert event.sender_id == str(sender.id)
    interaction = old_mail.get_component(MailInteractionComponent)
    assert interaction.read_by_id == str(reader.id)
    assert interaction.read_at_epoch == 17


def test_read_mail_is_idempotent_and_preserves_first_read_time():
    actor, _room_entity, _sender, reader, letter = _scenario()
    assert _read(actor, reader, letter, epoch=10).ok

    result = _read(actor, reader, letter, epoch=30)

    assert result.ok
    assert result.events[0].body == "Meet me by the old oak."
    assert result.events[0].read_at_epoch == 10
    assert letter.get_component(MailInteractionComponent).read_at_epoch == 10


def test_read_mail_rejection_paths():
    actor, room, _sender, reader, letter = _scenario()
    other_room = _room(actor.world, "Elsewhere")
    unreachable = spawn_letter(
        actor.world, text="far", sender_id="entity_1", addressee_id=str(reader.id)
    )
    other_room.add_relationship(Contains(mode=ContainmentMode.ROOM_CONTENT), unreachable.id)
    wrong_kind = spawn_entity(actor.world, [IdentityComponent(name="rock", kind="item")])
    _hold(reader, wrong_kind)
    other = _character(actor.world, room, "Shan")
    not_yours = spawn_letter(
        actor.world, text="private", sender_id="entity_1", addressee_id=str(other.id)
    )
    _hold(reader, not_yours)

    cases = (
        ("???", str(letter.id), "invalid character id"),
        (reader.id, "???", "invalid mail id"),
        (reader.id, "mail_9999", "mail does not exist"),
        (reader.id, str(unreachable.id), "mail is not reachable"),
        (reader.id, str(wrong_kind.id), "target is not mail"),
        (reader.id, str(not_yours.id), "that mail is not addressed to you"),
    )
    for character_id, mail_id, reason in cases:
        result = execute_handler(
            ReadMailHandler(), _ctx(actor), _cmd(character_id, "read-mail", mail_id=mail_id)
        )
        assert not result.ok
        assert result.reason == reason


def test_unpack_mail_moves_attachment_once_after_reading():
    actor, _room_entity, sender, reader, old_letter = _scenario()
    reader.remove_relationship(Contains, old_letter.id)
    actor.world.remove(old_letter.id)
    gift = spawn_entity(
        actor.world,
        [IdentityComponent(name="cookies", kind="item"), PortableComponent(), HoldableComponent()],
    )
    parcel = spawn_parcel(
        actor.world,
        text="Enjoy.",
        sender_id=str(sender.id),
        addressee_id=str(reader.id),
        wrapped_item_id=str(gift.id),
    )
    _hold(reader, parcel)
    parcel.add_relationship(Contains(mode=ContainmentMode.CONTAINER), gift.id)
    assert _read(actor, reader, parcel).ok

    result = execute_handler(
        UnpackMailHandler(),
        _ctx(actor, 20),
        _cmd(reader.id, "unpack-mail", mail_id=str(parcel.id)),
    )

    assert result.ok
    assert result.events[0].visibility is EventVisibility.PRIVATE
    assert result.events[0].attachment_ids == (str(gift.id),)
    assert holder_of(actor.world, gift.id).id == reader.id
    assert parcel.get_component(MailInteractionComponent).unpacked_at_epoch == 20
    again = execute_handler(
        UnpackMailHandler(),
        _ctx(actor, 21),
        _cmd(reader.id, "unpack-mail", mail_id=str(parcel.id)),
    )
    assert not again.ok
    assert again.reason == "mail is already unpacked"


def test_unpack_mail_rejects_unread_plain_and_missing_attachments():
    actor, _room_entity, sender, reader, letter = _scenario()
    unread = execute_handler(
        UnpackMailHandler(), _ctx(actor), _cmd(reader.id, "unpack-mail", mail_id=str(letter.id))
    )
    assert not unread.ok
    assert unread.reason == "you must read that mail first"
    assert _read(actor, reader, letter).ok
    plain = execute_handler(
        UnpackMailHandler(), _ctx(actor), _cmd(reader.id, "unpack-mail", mail_id=str(letter.id))
    )
    assert not plain.ok
    assert plain.reason == "that mail has no attachment"

    missing = spawn_parcel(
        actor.world,
        text="lost",
        sender_id=str(sender.id),
        addressee_id=str(reader.id),
        wrapped_item_id="item_9999",
    )
    _hold(reader, missing)
    assert _read(actor, reader, missing).ok
    result = execute_handler(
        UnpackMailHandler(), _ctx(actor), _cmd(reader.id, "unpack-mail", mail_id=str(missing.id))
    )
    assert not result.ok
    assert result.reason == "the mail attachment is missing"


def test_legacy_garden_mail_can_be_read_and_unpacked_as_its_reward_claim():
    actor = WorldActor()
    room = _room(actor.world)
    reader = _character(actor.world, room, "Kell")
    legacy = spawn_entity(
        actor.world,
        [
            IdentityComponent(name="mayor mail", kind="mail"),
            GardenMailComponent(
                subject="Thanks",
                body="The town appreciates your help.",
                reward_resource="coin",
                reward_quantity=2,
            ),
        ],
    )
    room.add_relationship(Contains(mode=ContainmentMode.ROOM_CONTENT), legacy.id)

    read = _read(actor, reader, legacy)
    assert read.ok
    assert read.events[0].subject == "Thanks"
    assert read.events[0].body == "The town appreciates your help."
    unpacked = execute_handler(
        UnpackMailHandler(),
        _ctx(actor, 20),
        _cmd(reader.id, "unpack-mail", mail_id=str(legacy.id)),
    )

    assert unpacked.ok
    assert legacy.get_component(GardenMailComponent).claimed is True
    attachment_id = parse_entity_id(unpacked.events[0].attachment_ids[0])
    assert attachment_id is not None
    reward = actor.world.get_entity(attachment_id)
    assert reward.get_component(ResourceStackComponent).resource_type == "coin"
    assert reward.get_component(ResourceStackComponent).quantity == 2
    assert attachment_id in contents(reader)
    again = execute_handler(
        UnpackMailHandler(), _ctx(actor), _cmd(reader.id, "unpack-mail", mail_id=str(legacy.id))
    )
    assert not again.ok
    assert again.reason == "mail is already unpacked"


def test_legacy_claimed_mail_cannot_be_unpacked_again():
    actor = WorldActor()
    room = _room(actor.world)
    reader = _character(actor.world, room, "Kell")
    legacy = spawn_entity(
        actor.world,
        [
            IdentityComponent(name="mail", kind="mail"),
            GardenMailComponent(subject="Old", claimed=True),
        ],
    )
    room.add_relationship(Contains(mode=ContainmentMode.ROOM_CONTENT), legacy.id)
    assert _read(actor, reader, legacy).ok

    result = execute_handler(
        UnpackMailHandler(), _ctx(actor), _cmd(reader.id, "unpack-mail", mail_id=str(legacy.id))
    )

    assert not result.ok
    assert result.reason == "mail is already unpacked"


def test_legacy_claim_mail_action_remains_accepted_after_reading():
    actor = WorldActor()
    room = _room(actor.world)
    reader = _character(actor.world, room, "Kell")
    legacy = spawn_entity(
        actor.world,
        [
            IdentityComponent(name="mail", kind="mail"),
            GardenMailComponent(subject="Old", reward_resource="coin", reward_quantity=1),
        ],
    )
    room.add_relationship(Contains(mode=ContainmentMode.ROOM_CONTENT), legacy.id)
    assert _read(actor, reader, legacy).ok

    result = execute_handler(
        ClaimMailHandler(),
        _ctx(actor),
        _cmd(reader.id, "claim-mail", mail_id=str(legacy.id)),
    )

    assert result.ok
    assert legacy.get_component(GardenMailComponent).claimed is True


def test_reply_mail_creates_addressed_draft_and_tracks_reply_time():
    actor, _room_entity, sender, reader, letter = _scenario()
    assert _read(actor, reader, letter).ok

    result = execute_handler(
        ReplyMailHandler(),
        _ctx(actor, 25),
        _cmd(reader.id, "reply-mail", mail_id=str(letter.id), text="I will be there."),
    )

    assert result.ok
    assert result.events[0].visibility is EventVisibility.PRIVATE
    assert result.events[0].addressee_id == str(sender.id)
    reply_id = parse_entity_id(result.events[0].reply_id)
    assert reply_id is not None
    assert reply_id in contents(reader)
    reply = actor.world.get_entity(reply_id).get_component(LetterComponent)
    assert reply.text == "I will be there."
    assert reply.sender_id == str(reader.id)
    assert reply.addressee_id == str(sender.id)
    assert letter.get_component(MailInteractionComponent).last_replied_at_epoch == 25


def test_reply_mail_rejects_unread_senderless_missing_self_and_empty_cases():
    actor, room, sender, reader, letter = _scenario()
    unread = execute_handler(
        ReplyMailHandler(),
        _ctx(actor),
        _cmd(reader.id, "reply-mail", mail_id=str(letter.id), text="hello"),
    )
    assert not unread.ok
    assert unread.reason == "you must read that mail first"

    legacy = spawn_entity(
        actor.world,
        [IdentityComponent(name="mail", kind="mail"), GardenMailComponent(subject="News")],
    )
    room.add_relationship(Contains(mode=ContainmentMode.ROOM_CONTENT), legacy.id)
    assert _read(actor, reader, legacy).ok
    senderless = execute_handler(
        ReplyMailHandler(),
        _ctx(actor),
        _cmd(reader.id, "reply-mail", mail_id=str(legacy.id), text="hello"),
    )
    assert not senderless.ok
    assert senderless.reason == "that mail has no sender"

    missing_sender = spawn_letter(
        actor.world,
        text="gone",
        sender_id="character_9999",
        addressee_id=str(reader.id),
    )
    _hold(reader, missing_sender)
    assert _read(actor, reader, missing_sender).ok
    missing = execute_handler(
        ReplyMailHandler(),
        _ctx(actor),
        _cmd(reader.id, "reply-mail", mail_id=str(missing_sender.id), text="hello"),
    )
    assert not missing.ok
    assert missing.reason == "the sender is no longer available"

    self_mail = spawn_letter(
        actor.world,
        text="note",
        sender_id=str(reader.id),
        addressee_id=str(reader.id),
    )
    _hold(reader, self_mail)
    assert _read(actor, reader, self_mail).ok
    self_reply = execute_handler(
        ReplyMailHandler(),
        _ctx(actor),
        _cmd(reader.id, "reply-mail", mail_id=str(self_mail.id), text="hello"),
    )
    assert not self_reply.ok
    assert self_reply.reason == "you cannot reply to yourself"

    assert _read(actor, reader, letter).ok
    empty = execute_handler(
        ReplyMailHandler(),
        _ctx(actor),
        _cmd(reader.id, "reply-mail", mail_id=str(letter.id), text="  "),
    )
    assert not empty.ok
    assert empty.reason == "a reply needs some text"
    assert actor.world.has_entity(sender.id)
