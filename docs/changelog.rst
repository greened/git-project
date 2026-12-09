..
    SPDX-FileCopyrightText: 2023-present David A. Greene <dag@obbligato.org>

..
    SPDX-License-Identifier: AGPL-3.0-or-later

..
    Copyright 2023 David A. Greene

..
    This file is part of git-project

..
    git-project is free software: you can redistribute it and/or modify it under
    the terms of the GNU Affero General Public License as published by the Free
    Software Foundation, either version 3 of the License, or (at your option)
    any later version.

..
    This program is distributed in the hope that it will be useful, but WITHOUT
    ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
    FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public License
    for more details.

..
    You should have received a copy of the GNU Affero General Public License
    along with git-project. If not, see <https://www.gnu.org/licenses/>.

ChangeLog
=========
`Unreleased`_
-------------

`0.1.6`_ - 2026-12-09
---------------------
Added
.....
- ``GitProjectError`` takes a ``status``, from 1 to 255, that git-project exits with in place of 255.
- ``Git.fork_point`` returns where a branch forked from a target as ``git merge-base --fork-point`` finds it, or None when the target's reflog does not hold it, and raises ``GitProjectError`` if git fails.
- ``Git.get_worktree_entries`` lists each worktree with its path, branch and HEAD and whether it is bare, locked or prunable. The main worktree or bare repository comes first.
- ``Git.get_operations_in_progress`` returns the merge, cherry-pick, revert, bisect, rebase, am or sequencer entries in a worktree's own gitdir, and ``Git.get_rebase_head_name`` returns the ref a rebase there is rebasing, or detached HEAD.
- ``Git.run_git`` runs the git CLI in a directory, optionally with the terminal attached. It returns git's exit status, and raises ``GitProjectError`` if git cannot run or times out.

Changed
.......
- git-project now needs git 2.24 or later.

Fixed
.....
- ``Git()`` and ``Git.reinit`` now raise ``GitProjectError`` for a repository libgit2 cannot open, such as one with reftable refs. A command run in one died with a ``GitError`` traceback before.

`0.1.5`_ - 2026-12-01
---------------------
Added
.....
- ``Git.get_remote_refnames`` returns the refnames a remote has, without HEAD, and raises ``GitProjectError`` if the remote cannot be reached.

Fixed
.....
- A command run from a worktree no longer fails, or takes the wrong worktree for the current one, when another worktree's ``gitdir`` file is unreadable or empty.

`0.1.4`_ - 2026-11-20
---------------------
Fixed
.....
- ``Git.add_worktree`` given a committish that is not a local branch, such as a
  SHA or a tag, now raises ``GitProjectError`` before it creates anything. It
  raised a ``TypeError`` or ``GitError`` before, after creating the worktree's
  parent directory.
- ``Git.checkout`` given a SHA, or any other committish with no ref, now
  detaches HEAD at its commit as ``git checkout`` does.
  ``Git.update_symbolic_ref`` given one now raises ``GitProjectError``, since a
  symbolic ref can only point at another ref. Both raised an ``AttributeError``
  before.
- ``Git.clone`` of an empty repository now points HEAD at the branch the
  remote's HEAD names, as ``git clone`` does, and without ``bare`` that
  branch tracks origin. Before, the clone got ``master`` or the local
  ``init.defaultBranch``. It still gets ``init.defaultBranch``, else
  ``master``, with a warning, for a url that may carry a credential or a
  remote that cannot be asked.

`0.1.3`_ - 2026-11-17
---------------------
Changed
.......
- Reading a key with several values as an attribute now gives a
  ``tuple`` instead of a ``frozenset``. Code that compares the value
  with a set, or uses set operations on it, needs ``set(...)``.

Fixed
.....
- ``Git.checkout``, ``Git.add_worktree``, ``Git.update_symbolic_ref`` and
  ``Git.committish_is_pushed`` now take a short name that is both a branch and
  a tag as the branch, and so do ``Project.branch_is_merged``,
  ``Project.branch_is_merged_remotely`` and ``Project.branch_is_pushed``. The
  tag was taken in its place. A checkout or a symbolic ref could then land on
  the tag, a worktree add failed, and a branch could be reported merged,
  unmerged, pushed or unpushed by the tag's commit. The new
  ``Git.branch_or_committish_ref`` does the lookup. An unmerged SHA given to
  ``Project.branch_is_merged`` or ``Project.branch_is_pushed`` now gives False
  instead of an ``AttributeError``.
- A key with several values now gives them in the same order on every
  run, the order git reads them from the config files. Before, the order
  changed from one run to the next, so choices and ``--menu=json`` built
  from such a key were reordered.
- ``run_command_with_shell`` no longer dies on a Ctrl-C or a SIGTERM while
  its command runs. It waits for the command and returns its status. A
  SIGTERM is sent on to the command, and so is a SIGINT when git-project is
  not in the terminal's foreground group. Before, git-project exited and left
  the command running. When the command dies of a signal, git-project now
  exits by the same signal, so a shell loop running it stops on a Ctrl-C.

`0.1.2`_ - 2026-10-22
---------------------
Fixed
.....
- ``Git.refname_is_merged`` now resolves a target given as a short branch
  name to that branch, and ``Project.branch_is_merged`` and
  ``Project.branch_is_pushed`` look up each project branch as a branch. A tag
  with the same name, such as a tag ``master``, was taken in its place. A
  branch could then be reported merged when only the tag contained it, or
  unmerged or unpushed when the project branch contained it.
- ``Git.clone`` and ``Git.fetch_remote`` run the git CLI for an ssh url
  without a password, so they use the ssh agent, ``~/.ssh/config`` and
  ``known_hosts`` as plain git does, and a Host alias now resolves. An ssh
  clone has the same branches, upstream config and remote ``HEAD`` as a
  libgit2 clone. A failure is a one-line ``GitProjectError`` that carries
  git's error. ssh sends keepalives, so a link that stops answering fails in
  about a minute. ``GIT_SSH_COMMAND`` turns that off, and so do
  ``GIT_SSH`` and ``core.sshCommand`` when ``ssh.id`` is unset. An ssh clone
  or fetch through git gives up after six hours. A libgit2 clone or fetch
  that reached an ssh server with no key to offer died with ``TypeError:
  credential does not implement interface``, and now fails with a one-line
  error.

`0.1.1`_ - 2026-10-19
---------------------
Added
.....
- ``ConfigObject.iter_idents`` lists the idents of the objects recorded under a subsection, so a plugin can offer them as ``candidates``.
- ``--menu=json`` gives each argument ``complete``, ``candidates`` and ``repeatable`` keys, set from new ``complete=`` and ``candidates=`` keywords to ``add_argument`` and from the argparse action.
- ``--menu=json-tree`` prints the whole command tree in one call, with each subcommand's menu nested under its ``menu`` key.

`0.1.0`_ - 2026-10-15
---------------------
Changed
.......
- ``--menu=json`` names an option by its long flag when it has one, and lists its other flags as aliases, whatever order they were declared in.
- Versions follow semantic versioning from 0.1.0. Before 1.0.0 a breaking change bumps the minor version, and a feature or a fix bumps the patch. From 1.0.0 on, a breaking change bumps the major version, a feature the minor and a fix the patch. ``--menu=json`` version 1 is part of that contract.

`0.0.44`_ - 2026-10-13
----------------------
Added
.....
- ``--menu=json`` prints the menu as one JSON object with a ``version`` field.
  Unlike the text form, it lists each subcommand's aliases and each argument's
  ``nargs`` and ``choices``.

Changed
.......
- ``--menu`` takes only ``text`` or ``json``. A command name after it is now an
  error, where it used to be ignored. Put ``--menu`` after the command, as in
  ``git <project> worktree --menu``.

Fixed
.....
- Loading a config object no longer writes the values it loaded into the
  repository's local config. Every command loads the project this way, so a
  single-valued key set in the project's section of the global or system config
  was copied into the local config on each run, even by a command that changes
  nothing. Removing a key that has no value in the local config no longer fails.
  Any value it has in another config file, such as the global or system config,
  stays in place.
- ``--menu`` now reports whether an option takes a value from the action
  argparse builds for it. An option added with ``action="append"``,
  ``action="extend"`` or a custom action class and no ``nargs`` was listed
  as taking no value, and one with a custom action and ``nargs=0`` as taking
  one.

`0.0.43`_ - 2026-10-07
----------------------
Changed
.......
- ``Git.remote_branch_exists`` and ``Git.delete_remote_branch`` run the
  git CLI instead of libgit2. They read ``~/.ssh/config`` and use the ssh
  agent, and a delete runs the ``pre-push`` hook. With ``ssh.id`` set they
  also pass ``~/.ssh/<id>`` to ssh. They raise ``GitProjectError``, not
  ``pygit2.GitError``, when the remote cannot be reached or refuses.

Removed
.......
- ``Git.LsRemotesCallbacks`` and ``Git.RemoteBranchDeleteCallback`` are
  gone, because no git-project method uses them.

Fixed
.....
- ``branch prune``, ``worktree rm`` and ``Project.prune_branch`` now
  delete the remote branch on a remote whose URL names a host alias from
  ``~/.ssh/config``.

`0.0.42`_ - 2026-10-06
----------------------
Added
.....
- A command can set ``write_project_defaults=False`` on its parser, so that
  git-project does not write the project's default ``branch`` and
  ``remote`` to the config. A dry run can then leave the config as it was.
- ``Project.get`` takes ``set_defaults``, True by default. With False, it
  does not write the defaults.

Changed
.......
- git-project writes the project defaults after the command line is
  parsed, not when it builds the project. So ``-h``, ``--version``,
  ``--menu`` and a command-line error no longer write them. The plugin
  hooks ``add_class_hooks``, ``add_arguments`` and ``modify_arguments``
  can see a project without its default branch and remote.

Fixed
.....
- ``branch prune``, ``worktree rm`` and ``Project.prune_branch`` stopped
  and kept the local branch when a remote could not be reached, such as
  one whose URL names a host alias from ``~/.ssh/config``, which libgit2
  does not read, or when a remote refused the delete. They now warn about
  that remote on stderr and delete the local branch.

`0.0.41`_ - 2026-10-06
----------------------
Removed
.......
- The ``GitProjectException`` alias is gone. Use ``GitProjectError``.
  core-plugins 0.0.28 is the first release that uses the new name, so an
  older core-plugins fails to import with this git-project.

Fixed
.....
- ``prune_worktree`` refused to prune a worktree with the message
  ``Will not prune existing worktree {name}``. It now names the worktree.
- ``ParserManagerMock.ParserMock`` compared unequal to an equal mock:
  ``==`` returned None, and ``!=`` returned True.

Security
........
- Substitution no longer evaluates a config value as a Python f-string.
  Before, any expression in braces ran, so a value from an included config
  file could run code. Now only ``{name}`` is replaced, and an expression
  such as ``{x.replace(...)}`` stays as written. A value may now contain
  ``'``, and a backslash in a value stays as written.

`0.0.40`_ - 2026-10-05
----------------------
Added
.....
- ``capture_command`` takes a list of arguments as well as a string.
- The package ships a ``py.typed`` marker, so mypy checks code that
  uses git-project against its annotations.

Changed
.......
- ``GitProjectException`` is now ``GitProjectError``. The old name still
  works as an alias, and a later release removes it.
- The ``git_project._contributing`` module is gone. The guide to working
  on git-project is in the docs only, and its Tests section is now the
  ``git_project.test_support`` package documentation.

Fixed
.....
- ``substitute_value``, ``substitute_command`` and ``run`` shared one
  default ``formats`` dict across calls, and ``substitute_value`` added its
  names to it. So within one process, an object could resolve a name it does
  not define to another object's value. Each call now works on its own copy,
  and a ``formats`` dict passed in is no longer changed.
- Removing one value of a config key failed when the value held a space.
  It was split into several arguments to ``git config --unset``. The pattern
  now reaches git as given, so a pattern escaped twice to get through that
  split must be escaped once.
- ``Git.get_git_common_dir`` returns an absolute path in a worktree that plain
  ``git worktree add`` made. It returned the relative path that git writes, so
  ``{git_common_dir}`` substituted ``../..`` there.

`0.0.39`_ - 2026-09-30
----------------------
Added
.....
- A guide to writing plugins, in the ``git_project.plugin`` module
  documentation, with the run lifecycle in ``git_project.main``.
- A guide to working on git-project itself, in the ``git_project._contributing``
  module documentation.

Changed
.......
- The PyPI description now ends with the newest release's changelog section
  and a link to the full changelog.
- ``git <project> -h`` now opens with a summary of git-project and of how the
  link name selects a project. It showed only the usage and the arguments
  before.
- The package description is rewritten. It now explains projects,
  configuration, scopes and substitution, and it warns that a substituted
  value is evaluated as Python. It also says to ask for help with
  ``git <project> -h``, because git sends ``git <project> --help`` to a man
  page.

Fixed
.....
- The package description named the GNU General Public License. git-project
  is licensed under the GNU Affero General Public License v3.0 or later, as
  its source headers and ``pyproject.toml`` already said.
- The package description now says how to create the ``git-<project>`` link
  that selects a project.
- ``ScopedConfigObject.get_scope`` found only the topmost scope. With more
  than one scope pushed, a lower scope was never found, so a ``{name}``
  substitution naming it could not be resolved.
- ``ParserManager.get_or_add_parser`` passed its name and key to
  ``add_parser`` in the wrong order. A parser it created was registered under
  the name and shown to the user as the key.
- A project whose name contains ``.`` or ``_``, such as one run through a
  ``git-fizz_bin`` link, lost its settings between runs. Its values were
  written to the ``fizz-bin`` section but read back from ``fizz_bin``.
- ``iter_command`` raised ``NameError`` instead of running. Its exit check
  read the status before the process had finished and then named two
  variables that do not exist. It now waits for the command, and a failure
  reports the exit status and the command's standard error.

`0.0.38`_ - 2026-09-24
----------------------
Added
.....
- ``prune_branch`` takes a ``keep_remote_branch`` keyword. It previously
  deleted the branch from every project remote as well as locally, so retiring
  a local branch destroyed the remote copy with it.

Changed
.......
- Python 3.10 or later is now required. ``list_heads`` needs it, and 1.15.1 is
  the last pygit2 that supports 3.9, so on 3.9 there is no installable pygit2
  carrying the API.
- pygit2 1.18.2 or later is now required, up from 1.15.1. The old range still
  resolved, so the package installed cleanly and then raised ``AttributeError``
  in use.

Fixed
.....
- ``git <project> clone`` did not work at all. ``Git.clone`` required an ssh ID,
  so the clone paths raised ``TypeError``. The ID is now optional, and a
  keypair is simply not offered when there is none. This also fixes
  ``fetch_remote``, ``remote_branch_exists`` and ``delete_remote_branch`` for
  any repository that never set ``ssh.id``.
- ``remote_branch_exists`` called ``Remote.ls_remotes()``, which pygit2 1.20
  removed. It now calls ``list_heads()`` and reads the fields off the
  ``RemoteHead`` objects.
- A ``Git`` re-pointed at a path with no repository stayed attached to the
  previous one. ``has_repo`` answered ``True``, so later work ran against the
  repository the caller had left. It now detaches, and ``has_repo`` answers
  ``False``.
- A ``Git`` built outside any repository named a missing private field rather
  than the real fault. ``reinit`` set the repository only when discovery
  succeeded, so most accessors raised ``AttributeError``. ``config`` named
  ``_config`` rather than ``_repo``, and ``committish_exists`` raised nothing
  at all and answered ``False``, which said the committish was absent. The
  repository accessors now raise ``GitProjectException`` naming the path that
  was searched.
- The Issues link on the PyPI project page returned 404. The URL named
  ``unknown/greened`` instead of ``greened/git-project``, a leftover from
  hatch's project template.
- The PyPI long description stopped at the separator after the badges, so
  everything from Installation on went unpublished. A second readme fragment
  now carries the rest.
- The Sphinx docs rendered no module documentation at all. ``automodule`` was
  asked for ``git-project``, which is not an importable name; it now asks for
  ``git_project``. No declared environment supplied Sphinx either, so a
  ``docs`` environment with Sphinx is now declared.

.. _Unreleased: https://github.com/greened/git-project/compare/v0.1.6...HEAD
.. _0.1.6: https://github.com/greened/git-project/compare/v0.1.5...v0.1.6
.. _0.1.5: https://github.com/greened/git-project/compare/v0.1.4...v0.1.5
.. _0.1.4: https://github.com/greened/git-project/compare/v0.1.3...v0.1.4
.. _0.1.3: https://github.com/greened/git-project/compare/v0.1.2...v0.1.3
.. _0.1.2: https://github.com/greened/git-project/compare/v0.1.1...v0.1.2
.. _0.1.1: https://github.com/greened/git-project/compare/v0.1.0...v0.1.1
.. _0.1.0: https://github.com/greened/git-project/compare/v0.0.44...v0.1.0
.. _0.0.44: https://github.com/greened/git-project/compare/v0.0.43...v0.0.44
.. _0.0.43: https://github.com/greened/git-project/compare/v0.0.42...v0.0.43
.. _0.0.42: https://github.com/greened/git-project/compare/v0.0.41...v0.0.42
.. _0.0.41: https://github.com/greened/git-project/compare/v0.0.40...v0.0.41
.. _0.0.40: https://github.com/greened/git-project/compare/v0.0.39...v0.0.40
.. _0.0.39: https://github.com/greened/git-project/compare/v0.0.38...v0.0.39
.. _0.0.38: https://github.com/greened/git-project/compare/v0.0.37...v0.0.38
