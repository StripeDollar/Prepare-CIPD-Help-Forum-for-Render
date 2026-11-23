from __future__ import annotations

import base64
import mimetypes
from io import BytesIO

import pymupdf
from django.template.loader import render_to_string

from orders.models import format_currency


INVOICE_PALETTES = {
    "ocean": {"primary": "#164e7a", "accent": "#31a6a0", "pale": "#e9f5f4"},
    "berry": {"primary": "#593276", "accent": "#c25a91", "pale": "#f7edf5"},
    "sunset": {"primary": "#c83c3c", "accent": "#e7655c", "pale": "#fff1ef"},
}


def render_invoice_pdf(invoice) -> bytes:
    """Render one styled, downloadable A4 PDF invoice using the app's PyMuPDF dependency."""

    signature_data_uri = ""
    if invoice.business_signature:
        try:
            with invoice.business_signature.open("rb") as signature_file:
                encoded_signature = base64.b64encode(signature_file.read()).decode("ascii")
            content_type = mimetypes.guess_type(invoice.business_signature.name)[0]
            if content_type in {"image/jpeg", "image/png"}:
                signature_data_uri = f"data:{content_type};base64,{encoded_signature}"
        except (OSError, ValueError):
            # The downloadable invoice remains available if signature storage
            # is temporarily unavailable.
            pass

    items = [
        {
            "description": item.description,
            "quantity": f"{item.quantity:,.2f}".rstrip("0").rstrip("."),
            "unit_price": format_currency(item.unit_price, invoice.currency),
            "line_total": format_currency(item.line_total, invoice.currency),
        }
        for item in invoice.items.all()
    ]
    html = render_to_string(
        "payments/invoice_pdf.html",
        {
            "invoice": invoice,
            "signature_data_uri": signature_data_uri,
            "items": items,
            "palette": INVOICE_PALETTES.get(invoice.style, INVOICE_PALETTES["sunset"]),
            "subtotal_display": format_currency(invoice.subtotal, invoice.currency),
            "discount_display": format_currency(invoice.discount_amount, invoice.currency),
            "taxable_display": format_currency(invoice.taxable_amount, invoice.currency),
            "tax_display": format_currency(invoice.tax_amount, invoice.currency),
            "total_display": format_currency(invoice.total_amount, invoice.currency),
        },
    )

    output = BytesIO()
    writer = pymupdf.DocumentWriter(output)
    media_box = pymupdf.paper_rect("a4")
    content_box = pymupdf.Rect(42, 40, media_box.width - 42, media_box.height - 40)
    story = pymupdf.Story(html=html)

    for _ in range(100):
        device = writer.begin_page(media_box)
        more, _ = story.place(content_box)
        story.draw(device)
        writer.end_page()
        if not more:
            break
    else:
        writer.close()
        raise ValueError("This invoice is too long to render as a PDF.")
    writer.close()

    document = pymupdf.open(stream=output.getvalue(), filetype="pdf")
    document.set_metadata(
        {
            "title": f"Invoice {invoice.invoice_number}",
            "author": invoice.business_name,
            "subject": f"Invoice for {invoice.customer_name}",
            "keywords": "invoice, accounts receivable",
        }
    )
    if invoice.business_logo:
        try:
            with invoice.business_logo.open("rb") as logo_file:
                document[0].insert_image(
                    pymupdf.Rect(media_box.width - 100, 42, media_box.width - 42, 100),
                    stream=logo_file.read(),
                    keep_proportion=True,
                )
        except (OSError, ValueError):
            # The rest of the invoice remains available if old logo storage is
            # temporarily unavailable.
            pass
    return document.tobytes(garbage=4, deflate=True)
