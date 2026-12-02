from ...orderdata import (
    bare_tin,
    client_name,
    document_date,
    invoice_lines,
    one_line,
)

# Fact.pt's documented limits for the client block. Every one of these is a single line:
# pretix's street is a TextField, so a buyer pressing Enter would otherwise send a newline
# and get the whole document rejected.
MAX_NAME = 100
MAX_ADDRESS = 100
MAX_CITY = 50
# items[].discount: "Um número entre 0.00 e 100.00 (2 casas decimais)".
DISCOUNT_PLACES = 2


def build_client_block(order, client_id=None, custom_field_is_nif=False):
    # Referencing an existing client by id sidesteps forceTin entirely — including the
    # case forceTin can't resolve on its own: Fact.pt refusing to upsert a tin that
    # already matches more than one client record ("Specify an ID").
    if client_id is not None:
        return {"id": client_id}

    ia = getattr(order, "invoice_address", None)
    tin = bare_tin(order, custom_field_is_nif=custom_field_is_nif)
    country = ia.country.code if ia and ia.country else "PT"

    client = {
        "name": client_name(order, MAX_NAME),
        "address": one_line(ia and ia.street, MAX_ADDRESS) or "-",
        "city": one_line(ia and ia.city, MAX_CITY) or "-",
        # A PT client needs a valid NNNN-NNN zip ("The zip is not a valid PT zip." for
        # "-"); 0000-000 passes, verified against the sandbox.
        "zip": one_line(ia and ia.zipcode, 30)
        or ("0000-000" if country == "PT" else "-"),
        "country": country,
    }

    if tin:
        client["tin"] = tin
        client["finalConsumer"] = False
        # Without it a NIF that already has a client on file fails with "clientBlock:
        # Force update is not true." Not a reliable upsert, though: on a real account it
        # added a second client for a NIF whose record had another name, and Fact.pt then
        # refused the document ("Multiple clients with same tin"). So this block is only
        # sent when _resolve_client_id found no active client for the NIF (or its search
        # failed) — an existing one is referenced by id.
        client["forceTin"] = True
        # Required on this branch only. Both hardcoded false because event ticket sales
        # never carry IRS/IRC withholding.
        # ponytail: hardcoded no-withholding; make per-event settings if that ever changes.
        client["retention"] = False
        client["ric"] = False
    else:
        # No NIF given (pretix asks for it, but optionally). Fact.pt's docs are explicit
        # that tin/ric/retention must *not* be declared here, and it then registers the
        # client under the final-consumer NIF 999999990 by itself — verified against the
        # sandbox, which returned {"tin": "999999990", "isFinalConsumer": true}.
        client["finalConsumer"] = True

    return client


def build_items_block(order, event_settings):
    # taxId/unitId come from the event's plugin settings, not from each item's own tax_rate.
    default_tax_id = event_settings.get("factpt_default_tax_id", as_type=int)
    default_unit_id = event_settings.get(
        "factpt_default_unit_id", as_type=int, default=1
    )
    default_type = event_settings.get("factpt_default_type", default="service")

    return [
        {
            "description": line.name[:150],
            # Fact.pt's `price` is the NET unit price: it adds taxId's VAT on top
            # (verified against the sandbox — 15.00 at 23% came back as gross 18.45).
            # pretix's prices are gross, so the tax has to come back out — see set_nets
            # for how. Needs the API key's series to have 8 decimal places: a 2-decimal
            # one rejects it, and its allowRound left invoices cents off in the sandbox.
            # ponytail: the 8-decimal net is unverified against Fact.pt; confirm with
            # one document at 15.00/23% that it comes back as gross 15.00.
            # Plain notation: str() of a zero Decimal is "0E-8" (lines at 0 are
            # dropped by invoice_lines, but a price string must never be exponent form).
            "price": format(line.price_net, "f"),
            "reference": line.reference[:20],
            "retention": False,
            "type": default_type,
            "unitId": default_unit_id,
            "taxId": default_tax_id,
            "quantity": line.qty,
            # A voucher or automatic discount, as the percentage Fact.pt takes ("entre
            # 0.00 e 100.00, 2 casas decimais"); set_nets derived `price` so that
            # price × (1 − discount) is the net actually paid. Omitted when there is
            # none — it's optional, and the payload stays what it always was.
            **({"discount": format(line.discount, "f")} if line.discount else {}),
        }
        for line in invoice_lines(order, discount_places=DISCOUNT_PLACES)
    ]


def build_payload(order, event_settings, identifier_id, client_id=None):
    return {
        "client": build_client_block(
            order,
            client_id=client_id,
            custom_field_is_nif=event_settings.get(
                "ptinvoicing_nif_custom_field", as_type=bool, default=False
            ),
        ),
        "document": {
            "date": document_date(order),
            "markPaid": True,
            "reference": order.code,
            "identifierId": identifier_id,
        },
        "items": build_items_block(order, event_settings),
    }


def build_credit_payload(order, identifier_id):
    # POST /documents/{id}/credit only accepts date/comments/reference/identifierId/
    # download/language — no client or items block, and the API only ever credits the
    # referenced document's full value (one credit note per document, "de valor igual ao
    # total do documento a creditar").
    return {
        "document": {
            "date": document_date(order),
            "reference": order.code,
            "identifierId": identifier_id,
        }
    }
