import re

from django.db.models import Q

from ccm.models import InstrumentJobAnnotation
from ccrv.models import (
    Project,
    ProtocolModel,
    Session,
    SessionAnnotation,
    SessionAnnotationFolder,
    StepAnnotation,
    StepReagent,
    TranscriptionTerm,
)
from ccrv.permissions import protocol_visible_to

PROMPT_CHARACTER_LIMIT = 600
UNNAMED_REAGENT = "Unnamed Reagent"
SCOPE_RANK = {
    TranscriptionTerm.SCOPE_PROTOCOL: 0,
    TranscriptionTerm.SCOPE_PROJECT: 1,
    TranscriptionTerm.SCOPE_GLOBAL: 2,
}


def _sessions_for_annotation(annotation):
    session_ids = set(SessionAnnotation.objects.filter(annotation=annotation).values_list("session_id", flat=True))
    session_ids.update(StepAnnotation.objects.filter(annotation=annotation).values_list("session_id", flat=True))
    if annotation.folder_id:
        session_ids.update(
            SessionAnnotationFolder.objects.filter(folder_id=annotation.folder_id).values_list("session_id", flat=True)
        )
    return Session.objects.filter(id__in=session_ids)


def _deduplicated(words):
    seen = set()
    result = []
    for word in words:
        cleaned = " ".join((word or "").split())
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _job_project_ids(annotation):
    return set(
        InstrumentJobAnnotation.objects.filter(
            annotation=annotation, instrument_job__project__isnull=False
        ).values_list("instrument_job__project_id", flat=True)
    )


def _vocabulary_for_annotation(annotation):
    sessions = _sessions_for_annotation(annotation)
    protocol_ids = list(ProtocolModel.objects.filter(sessions__in=sessions).values_list("id", flat=True).distinct())
    project_ids = set(Project.objects.filter(sessions__in=sessions).values_list("id", flat=True))
    project_ids.update(_job_project_ids(annotation))

    terms = TranscriptionTerm.objects.filter(
        Q(scope=TranscriptionTerm.SCOPE_PROTOCOL, protocol_id__in=protocol_ids)
        | Q(scope=TranscriptionTerm.SCOPE_PROJECT, project_id__in=project_ids)
        | Q(scope=TranscriptionTerm.SCOPE_GLOBAL, owner_id=annotation.owner_id)
    )
    recorder = annotation.owner
    visible = [term for term in terms.select_related("project", "protocol") if term.can_view(recorder)]
    ordered = sorted(visible, key=lambda term: (SCOPE_RANK[term.scope], term.created_at, term.id))

    visible_protocol_ids = [
        protocol.id
        for protocol in ProtocolModel.objects.filter(id__in=protocol_ids)
        if protocol_visible_to(protocol, recorder)
    ]
    reagent_names = (
        StepReagent.objects.filter(step__protocol_id__in=visible_protocol_ids)
        .exclude(reagent__name=UNNAMED_REAGENT)
        .order_by("step__protocol_id", "step__order", "id")
        .values_list("reagent__name", flat=True)
    )

    words = _deduplicated([term.text for term in ordered] + list(reagent_names))
    spoken_forms = {}
    for term in ordered:
        spoken = " ".join(term.spoken_form.split())
        if spoken and spoken.casefold() not in {key.casefold() for key in spoken_forms}:
            spoken_forms[spoken] = term.text
    return words, spoken_forms


def _build_prompt(words, limit=PROMPT_CHARACTER_LIMIT):
    chosen = []
    length = 1
    for word in words:
        added = len(word) + (2 if chosen else 0)
        if length + added > limit:
            break
        chosen.append(word)
        length += added
    return f"{', '.join(chosen)}." if chosen else ""


def _apply_spoken_forms(vtt, spoken_forms):
    if not vtt or not spoken_forms:
        return vtt
    patterns = [
        (re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, spoken.split())) + r"(?!\w)", re.IGNORECASE), text)
        for spoken, text in sorted(spoken_forms.items(), key=lambda item: -len(item[0]))
    ]
    lines = []
    for line in vtt.split("\n"):
        stripped = line.strip()
        if not stripped or "-->" in line or stripped.startswith(("WEBVTT", "NOTE")) or stripped.isdigit():
            lines.append(line)
            continue
        for pattern, text in patterns:
            line = pattern.sub(lambda match, text=text: text, line)
        lines.append(line)
    return "\n".join(lines)
