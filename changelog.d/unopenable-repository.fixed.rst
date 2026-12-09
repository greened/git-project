``Git()`` and ``Git.reinit`` now raise ``GitProjectError`` for a repository libgit2 cannot open, such as one with reftable refs. A command run in one died with a ``GitError`` traceback before.
