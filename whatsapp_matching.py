
from collections import defaultdict


VALID_ENTITY_TYPES = {"client", "lead"}


def classify_matches(matches):
    """
    Classify CRM records matching one WhatsApp number.

    Preserves contact-person names and generates display names.

    Multiple Client records are retained for manual verification.
    Multiple Lead records require manual review.
    """

    if not matches:
        return {
            "status": "unmatched",
            "entity_type": None,
            "entities": [],
            "evidence": []
        }

    entities_by_type = defaultdict(dict)

    for match in matches:
        entity_type = match.get("entity_type")
        entity_id = match.get("entity_id")

        if entity_type not in VALID_ENTITY_TYPES:
            continue

        if entity_id is None:
            continue

        key = (entity_type, entity_id)

        if key not in entities_by_type[entity_type]:
            entities_by_type[entity_type][key] = {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "entity_name": match.get("entity_name"),
                "matched_through": [],
                "matched_phones": [],
                "contact_names": []
            }

        entity = entities_by_type[entity_type][key]

        source = match.get("source")
        if source and source not in entity["matched_through"]:
            entity["matched_through"].append(source)

        matched_phone = match.get("matched_phone")
        if matched_phone and matched_phone not in entity["matched_phones"]:
            entity["matched_phones"].append(matched_phone)

        names = match.get("contact_names", [])

        if match.get("contact_name"):
            names = list(names) + [match["contact_name"]]

        for name in names:
            if name and name not in entity["contact_names"]:
                entity["contact_names"].append(name)

    clients = list(entities_by_type["client"].values())
    leads = list(entities_by_type["lead"].values())

    # Prepare final display names.
    all_entities = clients + leads

    for entity in all_entities:
        names = entity["contact_names"]

        entity["contact_name"] = (
            names[0] if len(names) == 1 else None
        )

        entity["contact_name_review"] = len(names) > 1

        entity["display_name"] = entity["entity_name"] or "Unknown"

        if entity["contact_name"]:
            entity["display_name"] += (
                f" ({entity['contact_name']})"
            )

    # Client matches take precedence over Lead matches.
    if clients:
        requires_review = (
            len(clients) > 1
            or any(
                entity["contact_name_review"]
                for entity in clients
            )
        )

        return {
            "status": "client",
            "entity_type": "client",
            "entities": clients,
            "requires_manual_verification": requires_review,
            "evidence": matches
        }

    if len(leads) == 1:
        requires_review = any(
            entity["contact_name_review"]
            for entity in leads
        )

        return {
            "status": "lead",
            "entity_type": "lead",
            "entities": leads,
            "requires_manual_verification": requires_review,
            "evidence": matches
        }

    if len(leads) > 1:
        return {
            "status": "review",
            "entity_type": "lead",
            "entities": leads,
            "requires_manual_verification": True,
            "evidence": matches
        }

    return {
        "status": "unmatched",
        "entity_type": None,
        "entities": [],
        "evidence": matches
    }

def resolve_indirect_matches(
    phone_matches,
    clients,
    leads,
    proposals,
    meetings,
    sales_pipeline,
    visits
):
    """
    Resolve phone matches from all supported CRM modules
    into their linked Client or Lead records.

    Uses lookup dictionaries to avoid repeated record scanning.
    Database-independent and read-only.
    """

    resolved = []

    # Build lookup indexes.
    clients_by_id = {}
    clients_by_proposal = defaultdict(list)

    leads_by_id = {}
    proposals_by_id = {}
    meetings_by_id = {}
    proposals_by_meeting = defaultdict(list)
    sales_by_id = {}
    visits_by_id = {}

    # Preserve the first matching Client for direct lookup.
    for client in clients:
        client_id = client.get("client_id")
        proposal_id = client.get("proposal_id")

        if client_id is not None:
            clients_by_id.setdefault(client_id, client)

        if proposal_id is not None:
            clients_by_proposal[proposal_id].append(client)

    for lead in leads:
        lead_id = lead.get("lead_id")

        if lead_id is not None:
            leads_by_id[lead_id] = lead

    for proposal in proposals:
        proposal_id = proposal.get("proposal_id")
        meeting_id = proposal.get("meeting_id")

        if proposal_id is not None:
            proposals_by_id[proposal_id] = proposal

        if meeting_id is not None:
            proposals_by_meeting[meeting_id].append(proposal)

    for meeting in meetings:
        meeting_id = meeting.get("meeting_id")

        if meeting_id is not None:
            meetings_by_id[meeting_id] = meeting

    # Preserve the first matching record for these direct lookups.
    for sales_record in sales_pipeline:
        sales_id = sales_record.get("sales_id")

        if sales_id is not None:
            sales_by_id.setdefault(sales_id, sales_record)

    for visit in visits:
        visit_id = visit.get("visit_id")

        if visit_id is not None:
            visits_by_id.setdefault(visit_id, visit)

    def add_entity(
        source,
        source_record_id,
        entity_type,
        entity,
        phone_match=None
    ):
        if not entity:
            return

        resolved_match = {
            "source": source,
            "source_record_id": source_record_id,
            "entity_type": entity_type,
            "entity_id": entity.get(
                "client_id" if entity_type == "client" else "lead_id"
            ),
            "entity_name": entity.get(
                "client_name" if entity_type == "client" else "name"
            ),
            "matched_phone": None,
            "contact_name": None,
            "contact_names": []
        }

        if phone_match:
            resolved_match["matched_phone"] = phone_match.get(
                "matched_phone"
            )
            resolved_match["contact_name"] = phone_match.get(
                "contact_name"
            )
            resolved_match["contact_names"] = list(
                phone_match.get("contact_names", [])
            )

        resolved.append(resolved_match)

    def resolve_proposal(
        proposal,
        source,
        source_record_id,
        phone_match=None
    ):
        if not proposal:
            return

        proposal_id = proposal.get("proposal_id")

        linked_clients = clients_by_proposal.get(proposal_id, [])

        if linked_clients:
            for client in linked_clients:
                add_entity(
                    source,
                    source_record_id,
                    "client",
                    client,
                    phone_match
                )
            return

        meeting = meetings_by_id.get(proposal.get("meeting_id"))

        if meeting:
            lead = leads_by_id.get(meeting.get("lead_id"))

            add_entity(
                source,
                source_record_id,
                "lead",
                lead,
                phone_match
            )

    # Resolve each phone match using indexed lookups.
    for match in phone_matches:

        source = match.get("source")
        record_id = match.get("source_record_id")

        if source == "Client":
            client = clients_by_id.get(record_id)

            add_entity(
                source, record_id, "client", client, match
            )

        elif source == "Lead":
            lead = leads_by_id.get(record_id)

            add_entity(
                source, record_id, "lead", lead, match
            )

        elif source == "Proposal":
            proposal = proposals_by_id.get(record_id)

            resolve_proposal(
                proposal, source, record_id, match
            )

        elif source == "SalesPipeline":
            sales_record = sales_by_id.get(record_id)

            if sales_record:
                proposal = proposals_by_id.get(
                    sales_record.get("proposal_id")
                )

                resolve_proposal(
                    proposal, source, record_id, match
                )

        elif source == "Meeting":
            meeting = meetings_by_id.get(record_id)

            if meeting:
                lead = leads_by_id.get(meeting.get("lead_id"))

                add_entity(
                    source, record_id, "lead", lead, match
                )

                for proposal in proposals_by_meeting.get(record_id, []):
                    resolve_proposal(
                        proposal, source, record_id, match
                    )

        elif source == "Visit":
            visit = visits_by_id.get(record_id)

            if visit:
                meeting_id = visit.get("meeting_id")
                meeting = meetings_by_id.get(meeting_id)

                if meeting:
                    lead = leads_by_id.get(meeting.get("lead_id"))

                    add_entity(
                        source, record_id, "lead", lead, match
                    )

                    for proposal in proposals_by_meeting.get(
                        meeting_id, []
                    ):
                        resolve_proposal(
                            proposal, source, record_id, match
                        )

    return resolved

def collect_phone_matches(
    incoming_phone,
    clients,
    leads,
    proposals,
    sales_pipeline,
    meetings,
    visits
):
    """
    Find CRM records containing the incoming WhatsApp number.

    Supports all six CRM sources.
    Preserves contact-person names extracted from phone fields.

    No database access or writes happen here.
    """

    from whatsapp_utils import (
        normalize_indian_mobile,
        extract_phone_numbers
    )

    target_phone = normalize_indian_mobile(incoming_phone)

    if not target_phone:
        return []

    sources = [
        ("Client", clients, "client_id", "mobile_no"),
        ("Lead", leads, "lead_id", "phone"),
        ("Proposal", proposals, "proposal_id", "phone_no_client"),
        ("SalesPipeline", sales_pipeline, "sales_id", "contact_no"),
        ("Meeting", meetings, "meeting_id", "contact_no"),
        ("Visit", visits, "visit_id", "contact_no"),
    ]

    matches = []
    seen_records = set()

    for source, records, id_field, phone_field in sources:

        for record in records:

            record_id = record.get(id_field)
            raw_value = record.get(phone_field)

            if record_id is None or not raw_value:
                continue

            extracted_numbers = extract_phone_numbers(raw_value)

            matched_numbers = [
                item
                for item in extracted_numbers
                if item["phone_e164"] == target_phone
            ]

            if not matched_numbers:
                continue

            unique_key = (source, record_id, target_phone)

            if unique_key in seen_records:
                continue

            seen_records.add(unique_key)

            contact_names = list(dict.fromkeys(
                name
                for item in matched_numbers
                for name in item.get("contact_names", [])
                if name
            ))

            contact_name = (
                contact_names[0]
                if len(contact_names) == 1
                else None
            )

            matches.append({
                "source": source,
                "source_record_id": record_id,
                "matched_phone": target_phone,
                "contact_name": contact_name,
                "contact_names": contact_names
            })

    return matches
