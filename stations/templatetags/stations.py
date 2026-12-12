"""The grossing page also links to a different role's work at embedding."""

from django import template

from stations.permissions import can_scan

register = template.Library()
register.simple_tag(can_scan)
