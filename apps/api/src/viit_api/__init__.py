"""FastAPI service: the only door to the data (rule 3).

Every route: verify the Supabase JWT -> load roles -> authorize(user, action, resource).
Long work is never done inside a request: routes create Procrastinate jobs.
"""
