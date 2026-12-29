from django import template

register = template.Library()


@register.filter
def peut(space, right):
    """`{% if space|peut:"inscription.create" %}` : le bouton ouvre-t-il une action permise, quelle que soit la page ?"""
    module, _, action = right.partition('.')
    return bool(space and getattr(space, 'school', None) and space.can(module, action or 'view'))
