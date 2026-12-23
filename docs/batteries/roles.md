# Roles and merging

Beanie separates application-level rights (`beanie.auth.Role`, see [Auth](auth.md)) from database access roles (`beanie.platform.access.AccessRole`, used by [Admin panel: server mode](admin-server.md) and the MCP server).

```python title="Define and merge AccessRoles"
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Prefix,
    Principal,
    Right,
)

analysts = AccessRole(
    name="analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    exclude=(Name("Salary"), Prefix("audit")),
    rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT}),
)
support = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"), Prefix("Order")),
    rights=frozenset({Right.READ, Right.CREATE, Right.EDIT}),
)

eff = Principal(
    name="ann",
    roles=(analysts, support),
    non_sensitive=frozenset({"Order", "Invoice", "Salary"}),
).effective
# eff.mode_on("Order") == Mode.NO_DELETE, eff.mode_on("Invoice") == Mode.READ_ONLY, eff.mode_on("Salary") is None
```

An `AccessRole` combines:

- how it chooses its collections (`Collections.ALL`, `Collections.NON_SENSITIVE`, or `Collections.SELECTED` with `Name` and `Prefix` matchers),
- a `mode` ceiling (`Mode.READ_ONLY`, `Mode.NO_DELETE`, or `Mode.FULL`),
- the `rights` the role holds,
- optional `exclude` matchers for collections the role must never reach.

When a person holds several roles (assigned by an administrator or synced from SSO groups), Beanie merges them into one `Effective` policy.

## The three modes

`Mode` is a ceiling on data operations for the collections a role allows (`READ_ONLY < NO_DELETE < FULL`). A data right in `rights` only counts when the role's mode ceiling permits it.

| Mode | Allowed data rights | What it prevents |
| --- | --- | --- |
| `Mode.READ_ONLY` (`read-only`) | View (`read`), Query (`aggregate`), Export (`export`), History (`history`) | Inserts, edits and deletes |
| `Mode.NO_DELETE` (`no-delete`) | View (`read`), Query (`aggregate`), Export (`export`), History (`history`), Add (`insert`), Change (`update`) | Deletes |
| `Mode.FULL` (`full`) | View (`read`), Query (`aggregate`), Export (`export`), History (`history`), Add (`insert`), Change (`update`), Delete (`delete`) | Nothing beyond the role's collections and exclusions |

Non-data rights (`Right.NOTEBOOK`, `Right.ASSISTANT`, `Right.MANAGE_USERS`, `Right.MANAGE_ROLES`, `Right.MANAGE_TOKENS`, `Right.APPROVE_ACCOUNTS`, and custom `StrEnum` rights of your app) are not capped by `Mode`.

## Collection sets and sensitive collections

The `collections` field selects one set rule for the whole role:

- `Collections.ALL`: every collection in the database.
- `Collections.NON_SENSITIVE`: every collection whose Beanie model has no `Sensitive` field (`non_sensitive`). Any collection with `Sensitive` fields (or without a model) is left out.
- `Collections.SELECTED`: only the collections matched by `select=[Name(...), Prefix(...)]`. At least one matcher is required. Naming a sensitive collection in `select` explicitly grants access to that collection.

Collection modes are sets, not a ladder: `Collections.SELECTED` can name a sensitive collection that `Collections.NON_SENSITIVE` never includes.

**Sensitive-collection warning:** when a role reads a collection with `Sensitive` fields (for example via `Collections.SELECTED` naming a sensitive collection, or `Collections.ALL`), both the admin panel role form and `beanie admin role create --models ...` display a warning naming the sensitive collection and its sensitive fields. See [Where Beanie hides sensitive data and where it does not](../odm/sensitive.md#where-beanie-hides-sensitive-data-and-where-it-does-not).

## The merge rule

When a person holds several roles, Beanie computes their `Effective` rights in one merge:

1. **Union of collection sets:** each role computes the set of collections it allows (`Collections.ALL`, `Collections.NON_SENSITIVE`, or `Collections.SELECTED`). The person reaches the **union** across all their roles.
2. **Exclusions always win:** every matcher in `exclude` on **any** role is subtracted from the union. An exclusion removes that collection even if another role has `Collections.ALL` or `Mode.FULL`.
3. **Per-collection mode ceiling:** each role's `mode` ceiling applies only to the collections **that role** allows. Where two roles allow the same collection, the higher ceiling applies on that collection (`READ_ONLY < NO_DELETE < FULL`).
4. **Data rights stay scoped to the role:** a data right counts on a collection only through a role that allows that collection, lists the right in `rights`, and whose `mode` ceiling includes it. One role's higher ceiling never lifts another role's rights. Non-data rights (such as `Right.NOTEBOOK`, `Right.ASSISTANT`, and `Right.MANAGE_USERS`) are the union across all roles.
5. **Built-in `ADMINISTRATOR` only:** only `beanie.auth.ADMINISTRATOR` gives full administrator access (`Mode.FULL` and every right on every collection, and it is not cut by exclusions of other roles). A custom role named `admin` or listing every `Right` is refused or treated as a normal role, never an administrator.
6. **Tokens only narrow:** a `TokenLimit` only narrows what the merged roles allow, and never carries `Right.NOTEBOOK`.

!!! warning "Adding a role can only narrow through an exclusion"
    **Adding a role can only narrow through an exclusion, never by having a lower mode.** Because collection sets and overlapping ceilings combine by union, giving a person an extra role with `Mode.READ_ONLY` on `Order` will not lower `Order` from `Mode.NO_DELETE` to `Mode.READ_ONLY`. To remove access to a collection, add an `exclude` matcher.

## Creating roles

The same `AccessRole` model powers Python code, the CLI, and the admin panel role form:

=== "Python"

    ```python
    from beanie.platform.access import (
        AccessRole,
        Collections,
        Mode,
        Name,
        Prefix,
        Right,
    )

    analysts = AccessRole(
        name="analysts",
        mode=Mode.READ_ONLY,  # (1)!
        collections=Collections.NON_SENSITIVE,  # (2)!
        exclude=(Name("Salary"), Prefix("audit")),  # (3)!
        rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT, Right.NOTEBOOK}),
        notebook_login="analysts",
    )
    ```

    1. Mode ceiling on every collection this role allows.
    2. Excludes collections whose Beanie model has `Sensitive[T]` fields.
    3. Exclusions always win over any other role a user holds.

=== "CLI"

    ```shell
    beanie admin --connection-string "$MONGODB_URI" role create analysts \
      --mode read-only \
      --collections non-sensitive \
      --exclude-name Salary \
      --exclude-prefix audit \
      --right read \
      --right aggregate \
      --right export \
      --right '$tools:notebook-direct' \
      --notebook-login analysts
    ```

=== "Admin Role Form"

    Open **Roles and users -> Roles -> New role**, choose **All non-sensitive collections** in the Collections dropdown, add `Salary` and prefix `audit` under **Excluded collections**, select **Read-only** mode, and tick **View**, **Query**, **Export**, and **Direct notebook**.

## Worked examples

Each example below uses `Principal(..., non_sensitive=NS).effective` (`beanie.platform.access.Principal`) with a set `NS` of non-sensitive collection names (here `Customer` is sensitive, so it is absent from `NS`).

### Two roles

`analysts` reads non-sensitive collections (`READ_ONLY`), excludes `Salary` and collections starting with `audit`, and holds `NOTEBOOK` and `EXPORT`. `support` edits `Customer` and collections starting with `Order` (`NO_DELETE`). Merging them gives `NO_DELETE` on `Customer` and `Order`, `READ_ONLY` on `Invoice`, `None` on `Salary`, `NOTEBOOK` globally, and no `EXPORT` on `Customer` (because `analysts` does not allow `Customer`).

```python
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Prefix,
    Principal,
    Right,
)

NS = frozenset(
    {"Invoice", "Order", "OrderLine", "Product", "Salary", "audit_log"}
)

analysts = AccessRole(
    name="analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    exclude=(Name("Salary"), Prefix("audit")),
    rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT, Right.NOTEBOOK}),
    notebook_login="analysts",
)
support = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"), Prefix("Order")),
    rights=frozenset({Right.READ, Right.CREATE, Right.EDIT}),
)

eff = Principal(
    name="ann", roles=(analysts, support), non_sensitive=NS
).effective
print("Customer:", eff.mode_on("Customer"))
print("Invoice:", eff.mode_on("Invoice"))
print("Order:", eff.mode_on("Order"))
print("Salary:", eff.mode_on("Salary"))
print("notebook:", eff.holds(Right.NOTEBOOK))
print("export Customer:", eff.holds(Right.EXPORT, "Customer"))
```

```text
Customer: no-delete
Invoice: read-only
Order: no-delete
Salary: None
notebook: True
export Customer: False
```

### Three roles

Adding a third role `billing` with `Mode.FULL` on `Invoice` raises `Invoice` to `Mode.FULL` while leaving `Order` at `Mode.NO_DELETE` and `Product` at `Mode.READ_ONLY`. `Right.DELETE` applies only on `Invoice` (where `billing` grants it), not on `Order`.

```python
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Prefix,
    Principal,
    Right,
)

NS = frozenset(
    {"Invoice", "Order", "OrderLine", "Product", "Salary", "audit_log"}
)

analysts = AccessRole(
    name="analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    exclude=(Name("Salary"), Prefix("audit")),
    rights=frozenset({Right.READ, Right.QUERY, Right.EXPORT, Right.NOTEBOOK}),
    notebook_login="analysts",
)
support = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"), Prefix("Order")),
    rights=frozenset({Right.READ, Right.CREATE, Right.EDIT}),
)
billing = AccessRole(
    name="billing",
    mode=Mode.FULL,
    collections=Collections.SELECTED,
    select=(Name("Invoice"),),
    rights=frozenset({Right.READ, Right.EDIT, Right.DELETE}),
)

eff = Principal(
    name="ann", roles=(analysts, support, billing), non_sensitive=NS
).effective
print("Invoice:", eff.mode_on("Invoice"))
print("Order:", eff.mode_on("Order"))
print("delete Invoice:", eff.holds(Right.DELETE, "Invoice"))
print("delete Order:", eff.holds(Right.DELETE, "Order"))
```

```text
Invoice: full
Order: no-delete
delete Invoice: True
delete Order: False
```

### Exclusion wins over any role

Even when one role grants `Collections.ALL` at `Mode.FULL`, an `exclude` on any other role removes the excluded collection from the merged result.

```python
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Principal,
    Right,
)

NS = frozenset({"Order", "Salary"})

everything = AccessRole(
    name="all-access",
    mode=Mode.FULL,
    collections=Collections.ALL,
    rights=frozenset({Right.READ, Right.DELETE}),
)
no_salary = AccessRole(
    name="no-salary",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("Customer"),),
    exclude=(Name("Salary"),),
    rights=frozenset({Right.READ}),
)

eff = Principal(
    name="ann", roles=(everything, no_salary), non_sensitive=NS
).effective
print("Salary:", eff.mode_on("Salary"))
print("sees Salary:", eff.sees("Salary"))
print("Order:", eff.mode_on("Order"))
```

```text
Salary: None
sees Salary: False
Order: full
```

### SELECTED plus NON_SENSITIVE

`Collections.NON_SENSITIVE` alone cannot reach a sensitive collection like `Customer`. Combining it with a `Collections.SELECTED` role that explicitly names `Customer` grants access to both non-sensitive collections and `Customer`.

```python
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Principal,
    Right,
)

NS = frozenset({"Invoice", "Product"})  # Customer is sensitive, not in NS

non_sens = AccessRole(
    name="non-sens",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    rights=frozenset({Right.READ}),
)
crm = AccessRole(
    name="crm",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("Customer"),),
    rights=frozenset({Right.READ}),
)

only_ns = Principal(
    name="ann", roles=(non_sens,), non_sensitive=NS
).effective
eff = Principal(
    name="ann", roles=(non_sens, crm), non_sensitive=NS
).effective
print("non_sensitive alone sees Customer:", only_ns.sees("Customer"))
print("merged sees Customer:", eff.sees("Customer"))
print("merged sees Invoice:", eff.sees("Invoice"))
```

```text
non_sensitive alone sees Customer: False
merged sees Customer: True
merged sees Invoice: True
```

### Adding a role can only narrow through an exclusion

Adding `order_reader` (`Mode.READ_ONLY` on `Prefix("Order")`) to `support` (`Mode.NO_DELETE` on `Prefix("Order")`) keeps `Order` at `Mode.NO_DELETE`. Only adding a role with `exclude=(Name("Order"),)` narrows `Order` away.

```python
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Prefix,
    Principal,
    Right,
)

NS = frozenset({"Order", "Product"})

support = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"), Prefix("Order")),
    rights=frozenset({Right.READ, Right.CREATE, Right.EDIT}),
)
order_reader = AccessRole(
    name="order-reader",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Prefix("Order"),),
    rights=frozenset({Right.READ, Right.EXPORT}),
)
no_orders = AccessRole(
    name="no-orders",
    mode=Mode.READ_ONLY,
    collections=Collections.SELECTED,
    select=(Name("Product"),),
    exclude=(Name("Order"),),
    rights=frozenset({Right.READ}),
)

without_exclusion = Principal(
    name="ann", roles=(support, order_reader), non_sensitive=NS
).effective
with_exclusion = Principal(
    name="ann", roles=(support, no_orders), non_sensitive=NS
).effective

print("with lower-mode role:", without_exclusion.mode_on("Order"))
print("with exclusion role:", with_exclusion.mode_on("Order"))
```

```text
with lower-mode role: no-delete
with exclusion role: None
```

## SSO group sync

In OIDC/SSO login (`OIDC(..., group_roles=...)` or `Create(..., group_roles=...)`, see [SSO, OAuth & OIDC](../auth/sso-oidc.md#roles-from-the-groups-of-the-provider)), `group_roles` maps identity-provider group names to `Role` objects (such as `AccessRole` instances and the built-in `ADMINISTRATOR`). Bare strings like `"admin"` are refused; claims never carry raw permissions.

When a person logs in with several SSO groups:

- Every group present in `group_roles` grants its mapped role name on `user.roles`.
- Groups absent from `group_roles` (such as `"coffee-club"`) are ignored.
- Unmanaged roles assigned manually on the user outside `group_roles` stay untouched, while managed roles are replaced to match the current login claims.
- When the person accesses the admin panel or MCP server, all of their matched `AccessRole` objects merge through the same rule above.

```python
from beanie.platform.access import (
    AccessRole,
    Collections,
    Mode,
    Name,
    Prefix,
    Principal,
    Right,
)
from beanie.auth import ADMINISTRATOR
from beanie.auth.oauth import OIDC

NS = frozenset({"Invoice", "Order", "Product", "Salary"})

analysts = AccessRole(
    name="analysts",
    mode=Mode.READ_ONLY,
    collections=Collections.NON_SENSITIVE,
    exclude=(Name("Salary"),),
    rights=frozenset({Right.READ, Right.QUERY, Right.NOTEBOOK}),
    notebook_login="analysts",
)
support = AccessRole(
    name="support",
    mode=Mode.NO_DELETE,
    collections=Collections.SELECTED,
    select=(Name("Customer"), Prefix("Order")),
    rights=frozenset({Right.READ, Right.CREATE, Right.EDIT}),
)

provider = OIDC(
    "okta",
    discovery_url="https://example.okta.com/.well-known/openid-configuration",
    client_id="client-1",
    client_secret="secret-1",
    groups_claim="groups",
    group_roles={
        "idp-analysts": analysts,
        "idp-support": support,
        "idp-admins": ADMINISTRATOR,
    },
)

claims = {"groups": ["idp-analysts", "idp-support", "coffee-club"]}
matched = tuple(
    provider.group_roles[group]
    for group in claims["groups"]
    if provider.group_roles and group in provider.group_roles
)
eff = Principal(name="ann", roles=matched, non_sensitive=NS).effective
print("roles:", [role.name for role in matched])
print("Customer:", eff.mode_on("Customer"))
print("Salary:", eff.mode_on("Salary"))
print("notebook:", eff.holds(Right.NOTEBOOK))
print("admin:", eff.administrator)
```

```text
roles: ['analysts', 'support']
Customer: no-delete
Salary: None
notebook: True
admin: False
```
