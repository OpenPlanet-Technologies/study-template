# Your study repository

This is where your work goes: every project of the roadmap, in one private repository of yours on GitHub. Push at the
end of every session. On every push the **OP Technologies check** runs here on GitHub's machines, and every morning
OP Technologies reads what you pushed, read-only.

## Once: set it up

1. **Make your copy.** On this template's page click **Use this template**, then **Create a new repository**. Give it
   a name (for example `cpp-study`) and choose **Private**.
2. **Get it onto your computer.** On your new repository's page, click **Code** and copy the address, then in a
   terminal:

   ```sh
   git clone https://github.com/<you>/cpp-study.git
   cd cpp-study
   ```

   Git asks you to sign in the first time. The simplest way is GitHub's own command line tool: `gh auth login`.
3. **Connect it to OP Technologies.** Sign in to the platform, open **Your machine**, and click **Connect GitHub**.
   GitHub asks **Install OP Technologies Connect**: choose **Only select repositories**, then this repository, then Install.
   OP Technologies can then read this repository and the results of its checks. It cannot change anything, and it
   cannot see your other repositories.

## Every session: the git you need

```sh
git pull                                   # start from what is on GitHub
git switch -c orderbook-matching           # a branch for what you work on (optional, and good practice)

# ... work, build, test ...

git status                                 # what changed
git add projects/orderbook                 # choose what goes into the commit
git commit -m "Orderbook: match limit orders at the best price"
git push -u origin orderbook-matching      # the first push of a branch; after that just: git push
```

- **Commit small and often**, with a message that says what changed and why. The history is part of your work.
- **Push before you stop.** What is not pushed is not there for the morning check.
- **Merge a branch** when its work is done: open a pull request on GitHub and merge it, or locally
  `git switch main && git merge orderbook-matching && git push`.
- **Never commit secrets** (passwords, keys, `.env` files) or build output. `.gitignore` keeps the usual ones out, and
  the check marks a push NOT PASS when it contains something that looks like a key. By then it is on GitHub, in the
  history: change that password or key at once, wherever it is used.

## The OP Technologies check

On every push GitHub runs `.github/workflows/op-check.yml`:

| Check | What it does |
|---|---|
| Hygiene | the changed files: secrets, build output, binaries, large files, debug prints, commented-out code |
| Build | CMake with warnings as errors (`-Wall -Wextra -Wpedantic -Werror`) |
| Tests | every test registered with `add_test`, through CTest |
| AddressSanitizer + UBSan | the tests again, built to catch memory errors and undefined behaviour |
| ThreadSanitizer | the tests again for data races, when your changes use threads |

The result is next to each commit on GitHub (a green tick or a red cross). Click it, then **Details**, for the summary
and the output of what failed. A check that cannot run (no tests yet, for example) is skipped, never failed.

You can run the same check on your own machine before you push:

```sh
python3 .github/op/op_check.py
```

**Leave `.github/` as it is.** A changed check still runs, but its results then count as your own claim, not as a
verified result.

## Where things go

```
CMakeLists.txt            builds every folder in projects/ that has a CMakeLists.txt
projects/
  hello/                  an example project: a library, a test, and how they are registered
    CMakeLists.txt
    src/
    tests/
.github/                  the OP Technologies check (leave it as it is)
```

For a new project, copy `projects/hello`, rename the folder, and give its targets names of their own
(`orderbook_lib`, `orderbook_tests`): every project shares one build. Delete `hello` once you have a project of your
own.

**Name each folder after the repository your roadmap's build task names**: the build of the order book week goes into
`projects/orderbook`. Every morning OP Technologies looks at what you pushed under that folder to judge the task, so
work in another folder, or work you did not push, does not count for it.

Build and test on your own machine:

```sh
cmake -S . -B build
cmake --build build
ctest --test-dir build --output-on-failure
```
