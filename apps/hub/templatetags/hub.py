from django import template

register = template.Library()


@register.filter
def chore_subtitle(chore, today):
    return chore.subtitle(today)
