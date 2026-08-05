"""Delivery of the Buyer Intent Queue to leadership."""

from taasflow_intent.delivery.adaptive_card import build_card, build_message
from taasflow_intent.delivery.teams import TeamsDelivery, DeliveryError

__all__ = ["build_card", "build_message", "TeamsDelivery", "DeliveryError"]
