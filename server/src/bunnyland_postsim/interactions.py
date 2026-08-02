"""Private mail reading, attachment unpacking, and reply drafting.

Postsim owns the physical postal lifecycle.  These verbs operate on collected, reachable
``LetterComponent`` entities and also adapt the older senderless Gardensim ``MailComponent``
without taking over Gardensim's compatibility ``claim-mail`` action.
"""

from __future__ import annotations

from dataclasses import replace

from bunnyland.core import (
    ContainmentMode,
    Contains,
    HoldableComponent,
    IdentityComponent,
    PortableComponent,
    reachable_ids,
)
from bunnyland.core.actions import ActionArgument, ActionDefinition, ActionEffort, effort_cost
from bunnyland.core.commands import Lane, SubmittedCommand
from bunnyland.core.ecs import parse_entity_id
from bunnyland.core.events import EventVisibility
from bunnyland.core.handlers import (
    HandlerContext,
    HandlerResult,
    planned,
    rejected,
    require_character,
    require_entity,
)
from bunnyland.core.mutations import (
    AddEdge,
    AddEntity,
    EntityReference,
    MutationPlan,
    RemoveEdge,
    SetComponent,
)
from bunnyland.simpacks.colonysim.mechanics import ResourceStackComponent
from bunnyland.simpacks.gardensim.mechanics import MailComponent as GardenMailComponent
from relics import Entity, EntityId

from .components import LetterComponent, MailInteractionComponent, ParcelComponent
from .events import MailReadEvent, MailRepliedEvent, MailUnpackedEvent
from .spatial import holder_of


def _interaction(mail: Entity) -> MailInteractionComponent:
    if mail.has_component(MailInteractionComponent):
        return mail.get_component(MailInteractionComponent)
    return MailInteractionComponent()


def _reachable_mail(
    ctx: HandlerContext, command: SubmittedCommand
) -> tuple[EntityId, Entity, Entity] | HandlerResult:
    character_id, character, rejection = require_character(ctx, command.character_id)
    if rejection is not None:
        return rejection
    mail_id, mail, rejection = require_entity(
        ctx,
        command.payload.get("mail_id"),
        invalid_reason="invalid mail id",
        missing_reason="mail does not exist",
    )
    if rejection is not None:
        return rejection
    if mail_id not in reachable_ids(ctx.world, character):
        return rejected("mail is not reachable")
    if not mail.has_component(LetterComponent) and not mail.has_component(GardenMailComponent):
        return rejected("target is not mail")
    if mail.has_component(LetterComponent):
        letter = mail.get_component(LetterComponent)
        if letter.addressee_id != str(character_id):
            return rejected("that mail is not addressed to you")
    return character_id, character, mail


class ReadMailHandler:
    """Privately disclose the body of reachable mail to its recipient."""

    command_type = "read-mail"

    def execute(self, ctx: HandlerContext, command: SubmittedCommand) -> HandlerResult:
        resolved = _reachable_mail(ctx, command)
        if isinstance(resolved, HandlerResult):
            return resolved
        character_id, _character, mail = resolved
        interaction = _interaction(mail)
        if interaction.read_by_id not in (None, str(character_id)):
            return rejected("that mail was read by someone else")

        if mail.has_component(LetterComponent):
            letter = mail.get_component(LetterComponent)
            subject = "letter"
            body = letter.text
            sender_id = letter.sender_id or None
        else:
            legacy = mail.get_component(GardenMailComponent)
            subject = legacy.subject
            body = legacy.body
            sender_id = None

        read_at = interaction.read_at_epoch
        if read_at is None:
            read_at = ctx.epoch
            interaction = replace(
                interaction,
                read_by_id=str(character_id),
                read_at_epoch=read_at,
            )
        return planned(
            MutationPlan((SetComponent(mail.id, interaction),)),
            MailReadEvent(
                **ctx.event_base(
                    visibility=EventVisibility.PRIVATE,
                    actor_id=str(character_id),
                    target_ids=(str(mail.id),),
                    mail_id=str(mail.id),
                    subject=subject,
                    body=body,
                    sender_id=sender_id,
                    read_at_epoch=read_at,
                )
            ),
        )


class UnpackMailHandler:
    """Transfer a physical attachment, or claim a legacy Gardensim mail reward, once."""

    command_type = "unpack-mail"

    def execute(self, ctx: HandlerContext, command: SubmittedCommand) -> HandlerResult:
        resolved = _reachable_mail(ctx, command)
        if isinstance(resolved, HandlerResult):
            return resolved
        character_id, _character, mail = resolved
        interaction = _interaction(mail)
        if interaction.read_by_id != str(character_id) or interaction.read_at_epoch is None:
            return rejected("you must read that mail first")
        if interaction.unpacked_at_epoch is not None:
            return rejected("mail is already unpacked")

        if mail.has_component(LetterComponent):
            return self._unpack_letter(ctx, character_id, mail, interaction)
        return self._unpack_legacy(ctx, character_id, mail, interaction)

    def _unpack_letter(
        self,
        ctx: HandlerContext,
        character_id,
        mail: Entity,
        interaction: MailInteractionComponent,
    ) -> HandlerResult:
        if not mail.has_component(ParcelComponent):
            return rejected("that mail has no attachment")
        raw_attachment = mail.get_component(ParcelComponent).wrapped_item_id
        attachment_id = parse_entity_id(raw_attachment)
        if attachment_id is None:
            return rejected("that mail has no attachment")
        if not ctx.world.has_entity(attachment_id):
            return rejected("the mail attachment is missing")
        attachment = ctx.world.get_entity(attachment_id)
        holder = holder_of(ctx.world, attachment_id)
        if holder is None or holder.id != mail.id:
            return rejected("mail is already unpacked")
        updated = replace(interaction, unpacked_at_epoch=ctx.epoch)
        return planned(
            MutationPlan(
                (
                    RemoveEdge(mail.id, attachment.id, Contains),
                    AddEdge(character_id, attachment.id, Contains(mode=ContainmentMode.INVENTORY)),
                    SetComponent(mail.id, updated),
                )
            ),
            MailUnpackedEvent(
                **ctx.event_base(
                    visibility=EventVisibility.PRIVATE,
                    actor_id=str(character_id),
                    target_ids=(str(mail.id), str(attachment.id)),
                    mail_id=str(mail.id),
                    attachment_ids=(str(attachment.id),),
                    unpacked_at_epoch=ctx.epoch,
                )
            ),
        )

    def _unpack_legacy(
        self,
        ctx: HandlerContext,
        character_id,
        mail: Entity,
        interaction: MailInteractionComponent,
    ) -> HandlerResult:
        legacy = mail.get_component(GardenMailComponent)
        if legacy.claimed:
            return rejected("mail is already unpacked")
        reward = (
            EntityReference() if legacy.reward_resource and legacy.reward_quantity > 0 else None
        )
        operations = []
        if reward is not None:
            resource = legacy.reward_resource
            assert resource is not None
            operations.extend(
                (
                    AddEntity(
                        (
                            IdentityComponent(
                                name=f"{legacy.reward_quantity} {resource}",
                                kind="resource",
                                tags=(resource,),
                            ),
                            ResourceStackComponent(
                                resource_type=resource,
                                quantity=legacy.reward_quantity,
                            ),
                            PortableComponent(can_pick_up=True),
                        ),
                        reference=reward,
                    ),
                    AddEdge(character_id, reward, Contains(mode=ContainmentMode.INVENTORY)),
                )
            )
        operations.extend(
            (
                SetComponent(mail.id, replace(legacy, claimed=True)),
                SetComponent(mail.id, replace(interaction, unpacked_at_epoch=ctx.epoch)),
            )
        )

        def event() -> MailUnpackedEvent:
            attachment_ids = (str(reward.require()),) if reward is not None else ()
            return MailUnpackedEvent(
                **ctx.event_base(
                    visibility=EventVisibility.PRIVATE,
                    actor_id=str(character_id),
                    target_ids=(str(mail.id), *attachment_ids),
                    mail_id=str(mail.id),
                    attachment_ids=attachment_ids,
                    unpacked_at_epoch=ctx.epoch,
                )
            )

        return planned(MutationPlan(tuple(operations)), event)


class ReplyMailHandler:
    """Create an addressed reply draft; posting still uses ``send-parcel``."""

    command_type = "reply-mail"

    def execute(self, ctx: HandlerContext, command: SubmittedCommand) -> HandlerResult:
        resolved = _reachable_mail(ctx, command)
        if isinstance(resolved, HandlerResult):
            return resolved
        character_id, character, mail = resolved
        interaction = _interaction(mail)
        if interaction.read_by_id != str(character_id) or interaction.read_at_epoch is None:
            return rejected("you must read that mail first")
        if not mail.has_component(LetterComponent):
            return rejected("that mail has no sender")
        original = mail.get_component(LetterComponent)
        if not original.sender_id:
            return rejected("that mail has no sender")
        sender_id = parse_entity_id(original.sender_id)
        if sender_id is None or not ctx.world.has_entity(sender_id):
            return rejected("the sender is no longer available")
        if sender_id == character_id:
            return rejected("you cannot reply to yourself")
        text = str(command.payload.get("text", "")).strip()
        if not text:
            return rejected("a reply needs some text")

        reply = EntityReference()
        updated = replace(interaction, last_replied_at_epoch=ctx.epoch)
        return planned(
            MutationPlan(
                (
                    AddEntity(
                        (
                            IdentityComponent(name="letter", kind="mail", tags=("postsim",)),
                            PortableComponent(),
                            HoldableComponent(slot="hand"),
                            LetterComponent(
                                text=text,
                                sender_id=str(character_id),
                                addressee_id=str(sender_id),
                            ),
                            MailInteractionComponent(),
                        ),
                        reference=reply,
                    ),
                    AddEdge(character.id, reply, Contains(mode=ContainmentMode.INVENTORY)),
                    SetComponent(mail.id, updated),
                )
            ),
            lambda: MailRepliedEvent(
                **ctx.event_base(
                    visibility=EventVisibility.PRIVATE,
                    actor_id=str(character_id),
                    target_ids=(str(mail.id), str(reply.require())),
                    mail_id=str(mail.id),
                    reply_id=str(reply.require()),
                    addressee_id=str(sender_id),
                    replied_at_epoch=ctx.epoch,
                )
            ),
        )


READ_MAIL_DEF = ActionDefinition(
    command_type="read-mail",
    title="Read mail",
    description="Privately read a reachable piece of mail addressed to you.",
    lane=Lane.WORLD,
    cost=effort_cost(action=ActionEffort.FREE),
    arguments={
        "mail_id": ActionArgument(
            title="Mail", description="The collected mail to read.", kind="entity", required=True
        )
    },
)

UNPACK_MAIL_DEF = ActionDefinition(
    command_type="unpack-mail",
    title="Unpack mail",
    description="Unpack the attachment or reward from mail you have read.",
    lane=Lane.WORLD,
    cost=effort_cost(action=ActionEffort.FREE),
    arguments={
        "mail_id": ActionArgument(
            title="Mail", description="The read mail to unpack.", kind="entity", required=True
        )
    },
)

REPLY_MAIL_DEF = ActionDefinition(
    command_type="reply-mail",
    title="Reply to mail",
    description="Write an addressed reply draft to the live sender of mail you have read.",
    lane=Lane.WORLD,
    cost=effort_cost(action=ActionEffort.ROUTINE),
    arguments={
        "mail_id": ActionArgument(
            title="Mail", description="The read mail to reply to.", kind="entity", required=True
        ),
        "text": ActionArgument(
            title="Text", description="What the reply says.", kind="string", required=True
        ),
    },
)

MAIL_INTERACTION_ACTION_DEFINITIONS = (READ_MAIL_DEF, UNPACK_MAIL_DEF, REPLY_MAIL_DEF)
MAIL_INTERACTION_ACTION_HANDLERS = (ReadMailHandler, UnpackMailHandler, ReplyMailHandler)


__all__ = [
    "MAIL_INTERACTION_ACTION_DEFINITIONS",
    "MAIL_INTERACTION_ACTION_HANDLERS",
    "READ_MAIL_DEF",
    "REPLY_MAIL_DEF",
    "UNPACK_MAIL_DEF",
    "ReadMailHandler",
    "ReplyMailHandler",
    "UnpackMailHandler",
]
