"""Everything that is written from ``core/tstd/protocol.py`` (TD-5566).

``protocol.py`` is the one place a wire message is described. ``source``
reads it; ``typescript``, ``schema``, ``guide`` and ``samples`` each write
one copy from that reading. ``scripts/generate_protocol.py`` is the command.

What a copy says beyond names and types comes from three places in the
Python source, each already the usual one for it:

- a class's docstring says what the message is;
- a ``#:`` comment above a field, a class or a value list describes that
  one thing for every reader of the wire. A plain ``#`` comment stays a note
  for whoever works on the engine, and is not copied;
- a line in a ``#:`` comment that starts with one of the tags below sets
  what the types alone cannot say.

Above a class:

- ``@guide text``: the message's row in ``docs/architecture.md``. Without
  it the row is the docstring.
- ``@always a, b``: fields with a default that the window may
  count on. Every other field with a default is optional in the window's
  types, since an older peer may leave it out.
- ``@omits a``: fields the engine leaves out when they are null. It writes
  every other field, nulls too, but for the next two.
- ``@local a, b``: fields only this computer's own window is sent. The engine
  leaves them out for a phone or another computer.
- ``@own a``: fields about the phone that reads them. Each phone is sent its own
  value, and a frame for every phone at once goes without.
- ``@name X``: the type's name in the window, when it is not the class's.
- ``@window no``: left out of the window's union, because the window is
  never sent it (or its transport takes it before the stores).
- ``@reply``: in neither union on purpose. The engine sends it straight to one
  client, outside a session's log, and it has no ``seq``. Any other message in
  neither union stops the script.
- ``@shapes A(x) | B(y, z)``: the message is one of these, each with only
  the fields named.

Above a field:

- ``@name X``: gives the field's type a name of its own in the window.
- ``@values "a", "b"``: the only values a plain string field holds.
- ``@notnull``: the window's type leaves null out, though the engine may
  send it.
"""
