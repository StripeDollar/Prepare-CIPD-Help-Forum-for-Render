"""``{% order_deadlines order as entries %}``: the deadlines this viewer may see."""

from django import template

from orders.deadlines import deadline_entries

register = template.Library()


@register.simple_tag(takes_context=True)
def order_deadlines(context, order):
    request = context.get("request")
    user = getattr(request, "user", None) or context.get("user")
    if not order or not user:
        return []
    return deadline_entries(order, user)
