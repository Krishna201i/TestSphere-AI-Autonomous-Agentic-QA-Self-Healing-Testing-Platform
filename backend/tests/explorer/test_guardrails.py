"""What the explorer refuses on a live site, in every language it knows (H2)."""

import pytest

from agents.explorer.guardrails import request_reason, risky_reason


@pytest.mark.parametrize("label", [
    "Delete account", "Eliminar cuenta", "Supprimer le compte", "Konto löschen", "Excluir conta",
    "Elimina account", "Account verwijderen", "アカウントを削除", "删除账户", "계정 삭제",
    "Jetzt kaufen", "Finalizar compra", "Passer la commande", "Afrekenen", "购买",
    "Cerrar sesión", "Se déconnecter", "Abmelden", "Uitloggen", "ログアウト",
    "Annuler la commande", "Cancelar suscripción", "Abo kündigen", "Résilier", "解約",
    "Überweisen", "Transferir", "转账", "Zurücksetzen", "Désactiver le compte", "Unsubscribe",
])
def test_risky_labels_are_refused_in_every_language(label):
    assert "looks like it would" in risky_reason(label, None, "look around the home page")


@pytest.mark.parametrize("label", [
    "Cancel", "Annuler", "Sign in", "Add to cart", "Ordina per prezzo", "Wissen", "Next", "Weiter", "Search",
])
def test_ordinary_labels_are_allowed(label):
    assert risky_reason(label, None, "look around the home page") is None


@pytest.mark.parametrize(("label", "goal", "allowed"), [
    ("Remove coupon", "remove the coupon", True),
    ("Remove account", "remove the coupon", False),  # one word in the goal no longer unlocks it everywhere
    ("Remove", "remove the coupon", True),
    ("Cancel subscription", "cancel my subscription", True),
    ("Cancel order", "cancel my subscription", False),
    ("Close account", "close my account", True),
    ("Close account", "deactivate notifications", False),
    ("Delete account", "delete account from the home page", True),
    ("Konto löschen", "lösche das Konto", True),
    ("Log out", "log out and check the login page", True),
])
def test_a_goal_unlocks_an_action_only_on_the_object_it_names(label, goal, allowed):
    assert (risky_reason(label, None, goal) is None) is allowed


def test_machine_names_count_too():
    # An "OK" button whose id says what it does
    assert "would delete" in risky_reason("OK", None, "look around", targets=["btn-delete-account"])
    assert "would delete" in risky_reason("Go", None, "look around", targets=["/account/deleteAccount"])
    # A bare icon: the object comes from where it posts
    assert risky_reason("✕", "/cart/remove/12", "remove the coupon") is not None
    assert risky_reason("Coupon ✕", "/cart/coupon/remove", "remove the coupon") is None
    assert risky_reason("Delete", None, "delete the coupon", targets=["delete-account"]) is not None
    # Text a person reads beyond the label (an ARIA label, a title)
    assert risky_reason("🗑", None, "look around", texts=["Supprimer"]) is not None


@pytest.mark.parametrize(("method", "url", "body", "goal", "blocked"), [
    ("DELETE", "https://x.test/api/items/3", None, "look around", True),
    ("DELETE", "https://x.test/api/items/3", None, "delete the item", False),
    ("POST", "https://x.test/account/delete", "", "look around", True),
    ("POST", "https://x.test/api/logout", "", "look around", True),
    ("POST", "https://x.test/comments", '{"text": "please delete this"}', "post a comment", False),  # text is data
    ("POST", "https://x.test/graphql", '{"operationName": "DeleteUser", "query": "mutation DeleteUser { deleteUser(id: 1) }"}',
     "look around", True),
    ("POST", "https://x.test/graphql", '{"query": "mutation { addComment(text: \\"x\\") { id } }"}', "add a comment", False),
    ("GET", "https://x.test/logout", None, "look around", False),  # the element check covers links
    ("PUT", "https://x.test/api/checkout", "{}", "look around", True),
])
def test_requests_that_would_act_are_refused(method, url, body, goal, blocked):
    assert (request_reason(method, url, body, goal) is not None) is blocked
