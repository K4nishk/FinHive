"""Sign-in providers, the memberships table and the seed command (ARB D-19 item 7).

On the owner's own machine the local passwords are not a security boundary: the
person who owns the disk can read the ledger and the key files anyway. They exist
so role behaviour is built and tested before the hosted phase, where Supabase Auth
and the server-side role checks are the boundary.
"""
