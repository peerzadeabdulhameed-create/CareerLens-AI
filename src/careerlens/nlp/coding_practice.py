"""Curated Coding Practice bank & secure SQL / remote sandbox evaluation engine."""

from __future__ import annotations

import ast
import json
import logging
import re
import sqlite3
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

from careerlens.config import AppSettings

_LOGGER = logging.getLogger(__name__)


class CodingTestCase(BaseModel):
    """Single deterministic test case definition."""

    model_config = ConfigDict(frozen=True)

    case_id: str
    label: str
    is_sample: bool = True
    setup_sql: str = ""
    expected_rows: tuple[tuple[Any, ...], ...] = ()
    input_repr: str = ""
    expected_output: str = ""
    harness_expr: str = ""


class CodingProblem(BaseModel):
    """Structured coding practice problem across Python, Java, SQL & DSA."""

    model_config = ConfigDict(frozen=True)

    problem_id: str
    language: str  # "python" | "java" | "sql" | "dsa"
    difficulty: str  # "easy" | "medium" | "hard"
    title: str
    topic_tags: tuple[str, ...]
    description: str
    constraints: tuple[str, ...]
    example_text: str
    starter_code: str
    test_cases: tuple[CodingTestCase, ...]
    harness_template: str = ""


class CodingCaseResult(BaseModel):
    """Outcome of executing or validating one test case."""

    model_config = ConfigDict(frozen=True)

    case_id: str
    label: str
    passed: bool
    status: str  # "passed" | "failed" | "error" | "unavailable"
    expected: str = ""
    actual: str = ""
    message: str = ""


class CodingExecutionReport(BaseModel):
    """Complete coding practice run/submit response without faking execution."""

    model_config = ConfigDict(frozen=True)

    problem_id: str
    language: str
    action_type: str  # "run" | "submit"
    execution_status: str  # "passed" | "failed" | "error" | "unavailable"
    syntax_valid: bool
    passed_tests: int
    total_tests: int
    summary_message: str
    error_message: str = ""
    sandbox_mode: str  # "sqlite_memory_readonly" | "remote_sandbox" | "unavailable_static_only"
    case_results: tuple[CodingCaseResult, ...] = ()


CODING_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("python", "Python"),
    ("java", "Java"),
    ("sql", "SQL"),
    ("dsa", "Data Structures & Algorithms"),
)

CODING_DIFFICULTIES: tuple[str, ...] = ("easy", "medium", "hard")


_PROBLEMS: tuple[CodingProblem, ...] = (
    # ---------------- PYTHON ----------------
    CodingProblem(
        problem_id="py-unique-skills-norm",
        language="python",
        difficulty="easy",
        title="Normalize & Deduplicate Skill List",
        topic_tags=("Strings", "Sets", "Order Preservation"),
        description=(
            "Given a list of raw skill strings containing extra whitespace and mixed casing, "
            "return a list of unique normalized skills preserving first-seen order in lowercase."
        ),
        constraints=(
            "0 <= len(skills) <= 10,000",
            "Ignore empty or whitespace-only entries.",
            "Target O(n) time and O(n) space.",
        ),
        example_text=(
            "Input: [' Python ', 'SQL', 'python', ' ', 'FastAPI']\n"
            "Output: ['python', 'sql', 'fastapi']"
        ),
        starter_code=(
            "def normalize_skills(skills: list[str]) -> list[str]:\n"
            "    # Write your solution here\n"
            "    seen = set()\n"
            "    result = []\n"
            "    return result\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Mixed case & whitespace",
                is_sample=True,
                input_repr="[' Python ', 'SQL', 'python', ' ', 'FastAPI']",
                expected_output="['python', 'sql', 'fastapi']",
                harness_expr="normalize_skills([' Python ', 'SQL', 'python', ' ', 'FastAPI'])",
            ),
            CodingTestCase(
                case_id="tc2",
                label="Empty input",
                is_sample=False,
                input_repr="['  ', '']",
                expected_output="[]",
                harness_expr="normalize_skills(['  ', ''])",
            ),
        ),
    ),
    CodingProblem(
        problem_id="py-rate-limiter-window",
        language="python",
        difficulty="medium",
        title="Sliding-Window API Request Counter",
        topic_tags=("Queues", "Backend", "Sliding Window"),
        description=(
            "Given sorted request timestamps (in seconds) and a window size W, return for each "
            "request how many total requests fell inside `[t - W, t]` inclusive."
        ),
        constraints=(
            "Timestamps are non-decreasing integers.",
            "Target O(n) amortized time using collections.deque.",
        ),
        example_text=("Input: timestamps=[1, 2, 10, 12], W=5\nOutput: [1, 2, 1, 2]"),
        starter_code=(
            "from collections import deque\n\n"
            "def count_window_requests(timestamps: list[int], window: int) -> list[int]:\n"
            "    # Use deque to keep timestamps inside [t - window, t]\n"
            "    return []\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Sample window W=5",
                is_sample=True,
                input_repr="[1, 2, 10, 12], 5",
                expected_output="[1, 2, 1, 2]",
                harness_expr="count_window_requests([1, 2, 10, 12], 5)",
            ),
            CodingTestCase(
                case_id="tc2",
                label="All inside boundary",
                is_sample=False,
                input_repr="[0, 5, 5, 10], 5",
                expected_output="[1, 2, 3, 3]",
                harness_expr="count_window_requests([0, 5, 5, 10], 5)",
            ),
        ),
    ),
    CodingProblem(
        problem_id="py-lru-cache-clean",
        language="python",
        difficulty="hard",
        title="Design Thread-Safe O(1) LRU Cache",
        topic_tags=("Data Structures", "OrderedDict", "Caching"),
        description=(
            "Implement an `LRUCache(capacity)` supporting `get(key) -> int` (`-1` if missing) and "
            "`put(key, value)` evicting the least recently used key when full in O(1) time."
        ),
        constraints=("1 <= capacity <= 5,000", "Avoid linear scans on get or put."),
        example_text=("LRUCache(2): put(1,10), put(2,20), get(1)->10, put(3,30), get(2)->-1"),
        starter_code=(
            "from collections import OrderedDict\n\n"
            "class LRUCache:\n"
            "    def __init__(self, capacity: int) -> None:\n"
            "        self.capacity = capacity\n"
            "        self.store: OrderedDict[int, int] = OrderedDict()\n\n"
            "    def get(self, key: int) -> int:\n"
            "        return -1\n\n"
            "    def put(self, key: int, value: int) -> None:\n"
            "        pass\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Capacity eviction check",
                is_sample=True,
                input_repr="cap=2 ops",
                expected_output="[10, -1]",
                harness_expr=(
                    "(lambda c: [c.put(1,10), c.put(2,20), c.get(1), "
                    "c.put(3,30), c.get(2)][2::2])(LRUCache(2))"
                ),
            ),
            CodingTestCase(
                case_id="tc2",
                label="Update refreshes recency",
                is_sample=False,
                input_repr="cap=2 refresh",
                expected_output="[20, 15]",
                harness_expr=(
                    "(lambda c: [c.put(1,10), c.put(2,20), c.put(1,15), "
                    "c.put(3,30), c.get(2), c.get(1)][4:])(LRUCache(2))"
                ),
            ),
        ),
    ),
    # ---------------- JAVA ----------------
    CodingProblem(
        problem_id="java-valid-anagram",
        language="java",
        difficulty="easy",
        title="Case-Insensitive Valid Anagram",
        topic_tags=("Strings", "Frequency Array", "Java"),
        description=(
            "Write `boolean isAnagram(String s, String t)` returning true if `s` and `t` contain "
            "the exact same ASCII letters ignoring spaces and case."
        ),
        constraints=("Null inputs must return false.", "Time O(n), constant extra space."),
        example_text='Input: s = "Dormitory", t = "Dirty room"\nOutput: true',
        starter_code=(
            "public class Solution {\n"
            "    public static boolean isAnagram(String s, String t) {\n"
            "        if (s == null || t == null) return false;\n"
            "        // Implement frequency count\n"
            "        return false;\n"
            "    }\n"
            "}\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Mixed spaces & case",
                is_sample=True,
                input_repr='"Dormitory", "Dirty room"',
                expected_output="true",
                harness_expr='String.valueOf(Solution.isAnagram("Dormitory", "Dirty room"))',
            ),
            CodingTestCase(
                case_id="tc2",
                label="Non-anagram rejection",
                is_sample=False,
                input_repr='"Java", "Python"',
                expected_output="false",
                harness_expr='String.valueOf(Solution.isAnagram("Java", "Python"))',
            ),
        ),
    ),
    CodingProblem(
        problem_id="java-top-k-logs",
        language="java",
        difficulty="medium",
        title="Top K Frequent API Endpoints",
        topic_tags=("HashMap", "PriorityQueue", "Java"),
        description=(
            "Given an array of endpoint strings, return the `k` most frequent endpoints sorted "
            "by descending frequency (ties broken lexicographically)."
        ),
        constraints=("1 <= endpoints.length <= 20,000", "Target O(n log k) with a min-heap."),
        example_text='Input: ["/jobs", "/coach", "/jobs", "/resume"], k = 2 -> ["/jobs", "/coach"]',
        starter_code=(
            "import java.util.*;\n\n"
            "public class Solution {\n"
            "    public static List<String> topKEndpoints(String[] endpoints, int k) {\n"
            "        List<String> ans = new ArrayList<>();\n"
            "        // Build HashMap + PriorityQueue\n"
            "        return ans;\n"
            "    }\n"
            "}\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Frequency + tie break",
                is_sample=True,
                input_repr='["/jobs", "/coach", "/jobs", "/resume"], k=2',
                expected_output="[/jobs, /coach]",
                harness_expr=(
                    'String.valueOf(Solution.topKEndpoints(new String[]{"/jobs","/coach","/jobs","/resume"}, 2))'
                ),
            ),
            CodingTestCase(
                case_id="tc2",
                label="Lexicographical tie break",
                is_sample=False,
                input_repr='["/b", "/a"], k=1',
                expected_output="[/a]",
                harness_expr='String.valueOf(Solution.topKEndpoints(new String[]{"/b","/a"}, 1))',
            ),
        ),
    ),
    CodingProblem(
        problem_id="java-merge-intervals",
        language="java",
        difficulty="hard",
        title="Merge Overlapping Interview Slots",
        topic_tags=("Sorting", "Intervals", "Java"),
        description=(
            "Given `int[][] intervals` representing `[start, end]` timestamps, merge all "
            "overlapping interview schedules and return a sorted compact array."
        ),
        constraints=("Preserve single-point overlaps [1,4] & [4,5] -> [1,5].",),
        example_text="Input: [[1,3],[2,6],[8,10]] -> [[1,6],[8,10]]",
        starter_code=(
            "import java.util.*;\n\n"
            "public class Solution {\n"
            "    public static int[][] mergeSlots(int[][] intervals) {\n"
            "        if (intervals == null || intervals.length == 0) return new int[0][0];\n"
            "        Arrays.sort(intervals, Comparator.comparingInt(a -> a[0]));\n"
            "        return intervals;\n"
            "    }\n"
            "}\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Standard overlap merge",
                is_sample=True,
                input_repr="[[1,3],[2,6],[8,10]]",
                expected_output="[[1, 6], [8, 10]]",
                harness_expr=(
                    "java.util.Arrays.deepToString(Solution.mergeSlots(new int[][]{{1,3},{2,6},{8,10}}))"
                ),
            ),
            CodingTestCase(
                case_id="tc2",
                label="Touch endpoint overlap",
                is_sample=False,
                input_repr="[[1,4],[4,5]]",
                expected_output="[[1, 5]]",
                harness_expr=(
                    "java.util.Arrays.deepToString(Solution.mergeSlots(new int[][]{{1,4},{4,5}}))"
                ),
            ),
        ),
    ),
    # ---------------- SQL (Executes genuinely in isolated :memory: SQLite!) ----------------
    CodingProblem(
        problem_id="sql-city-openings",
        language="sql",
        difficulty="easy",
        title="Active Paid Internships in Bengaluru",
        topic_tags=("SELECT", "WHERE", "ORDER BY"),
        description=(
            "Table `internships(id, company, city, stipend_inr, is_active)`. Write a SELECT query "
            "returning `(company, stipend_inr)` for active Bengaluru internships offering stipend >= "
            "20000, sorted by `stipend_inr DESC, company ASC`."
        ),
        constraints=("Return exact columns: company, stipend_inr", "Read-only SELECT query only."),
        example_text="Expected order: highest paid Bengaluru internships first.",
        starter_code=(
            "SELECT company, stipend_inr\n"
            "FROM internships\n"
            "WHERE city = 'Bengaluru'\n"
            "  AND is_active = 1\n"
            "  AND stipend_inr >= 20000\n"
            "ORDER BY stipend_inr DESC, company ASC;"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Sample Bengaluru stipend dataset",
                is_sample=True,
                setup_sql=(
                    "CREATE TABLE internships (id INT, company TEXT, city TEXT, stipend_inr INT, is_active INT);"
                    "INSERT INTO internships VALUES "
                    "(1,'Razorpay','Bengaluru',35000,1),"
                    "(2,'Zoho','Chennai',25000,1),"
                    "(3,'Atlassian','Bengaluru',50000,1),"
                    "(4,'OldCorp','Bengaluru',40000,0),"
                    "(5,'StartupX','Bengaluru',12000,1);"
                ),
                expected_rows=(("Atlassian", 50000), ("Razorpay", 35000)),
            ),
            CodingTestCase(
                case_id="tc2",
                label="Tie-break sorting by company ASC",
                is_sample=False,
                setup_sql=(
                    "CREATE TABLE internships (id INT, company TEXT, city TEXT, stipend_inr INT, is_active INT);"
                    "INSERT INTO internships VALUES "
                    "(1,'Infosys','Bengaluru',25000,1),"
                    "(2,'CRED','Bengaluru',25000,1),"
                    "(3,'Wipro','Pune',30000,1);"
                ),
                expected_rows=(("CRED", 25000), ("Infosys", 25000)),
            ),
        ),
    ),
    CodingProblem(
        problem_id="sql-dept-avg-skills",
        language="sql",
        difficulty="medium",
        title="Average Score per Interview Category",
        topic_tags=("GROUP BY", "HAVING", "ROUND"),
        description=(
            "Table `practice_runs(id, candidate_id, category, score)`. Write a SELECT query "
            "returning `(category, ROUND(AVG(score), 1) AS avg_score)` for categories with at "
            "least 2 attempts, ordered by `avg_score DESC, category ASC`."
        ),
        constraints=(
            "Include only categories having COUNT(*) >= 2",
            "Round avg_score to 1 decimal.",
        ),
        example_text="Output columns: category, avg_score",
        starter_code=(
            "SELECT category, ROUND(AVG(score), 1) AS avg_score\n"
            "FROM practice_runs\n"
            "GROUP BY category\n"
            "HAVING COUNT(*) >= 2\n"
            "ORDER BY avg_score DESC, category ASC;"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Multiple categories with HAVING filter",
                is_sample=True,
                setup_sql=(
                    "CREATE TABLE practice_runs (id INT, candidate_id INT, category TEXT, score REAL);"
                    "INSERT INTO practice_runs VALUES "
                    "(1,10,'technical',80),(2,10,'technical',90),"
                    "(3,10,'coding',70),(4,10,'coding',85),"
                    "(5,10,'hr',95);"
                ),
                expected_rows=(("technical", 85.0), ("coding", 77.5)),
            ),
            CodingTestCase(
                case_id="tc2",
                label="Multi-user aggregation & tie ordering",
                is_sample=False,
                setup_sql=(
                    "CREATE TABLE practice_runs (id INT, candidate_id INT, category TEXT, score REAL);"
                    "INSERT INTO practice_runs VALUES "
                    "(1,1,'sql',80),(2,2,'sql',80),"
                    "(3,1,'behavioral',70),(4,2,'behavioral',90);"
                ),
                expected_rows=(("behavioral", 80.0), ("sql", 80.0)),
            ),
        ),
    ),
    CodingProblem(
        problem_id="sql-top-candidate-window",
        language="sql",
        difficulty="hard",
        title="Highest Mock Score per Role Track",
        topic_tags=("Window Functions", "RANK", "CTE"),
        description=(
            "Table `mock_scores(candidate, role_track, score)`. Return `(role_track, candidate, score)` "
            "for the top scorer in each `role_track`. Break ties alphabetically by `candidate ASC`, "
            "ordered by `role_track ASC`."
        ),
        constraints=("Use ROW_NUMBER() OVER (PARTITION BY role_track ...)",),
        example_text="Returns 1 winning candidate per role_track.",
        starter_code=(
            "WITH ranked AS (\n"
            "    SELECT role_track, candidate, score,\n"
            "           ROW_NUMBER() OVER (\n"
            "               PARTITION BY role_track\n"
            "               ORDER BY score DESC, candidate ASC\n"
            "           ) AS rn\n"
            "    FROM mock_scores\n"
            ")\n"
            "SELECT role_track, candidate, score\n"
            "FROM ranked\n"
            "WHERE rn = 1\n"
            "ORDER BY role_track ASC;"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Partition top scorer with tie break",
                is_sample=True,
                setup_sql=(
                    "CREATE TABLE mock_scores (candidate TEXT, role_track TEXT, score INT);"
                    "INSERT INTO mock_scores VALUES "
                    "('Riya','Backend',88),('Aman','Backend',88),"
                    "('Neha','Data',92),('Dev','Data',81);"
                ),
                expected_rows=(("Backend", "Aman", 88), ("Data", "Neha", 92)),
            ),
            CodingTestCase(
                case_id="tc2",
                label="Three role tracks",
                is_sample=False,
                setup_sql=(
                    "CREATE TABLE mock_scores (candidate TEXT, role_track TEXT, score INT);"
                    "INSERT INTO mock_scores VALUES "
                    "('A','Cloud',75),('B','Cloud',84),('C','AI',91),('D','Web',79);"
                ),
                expected_rows=(("AI", "C", 91), ("Cloud", "B", 84), ("Web", "D", 79)),
            ),
        ),
    ),
    # ---------------- DSA ----------------
    CodingProblem(
        problem_id="dsa-two-sum-indices",
        language="dsa",
        difficulty="easy",
        title="Two Sum Index Pair",
        topic_tags=("Arrays", "Hash Map", "O(n)"),
        description=(
            "Given an integer array `nums` and integer `target`, return indices `(i, j)` with "
            "`i < j` such that `nums[i] + nums[j] == target`."
        ),
        constraints=("Avoid O(n^2) nested loops.", "Guaranteed at most one valid answer pair."),
        example_text="Input: nums = [2, 7, 11, 15], target = 9 -> (0, 1)",
        starter_code=(
            "def two_sum(nums: list[int], target: int) -> tuple[int, int] | None:\n"
            "    seen: dict[int, int] = {}\n"
            "    for idx, val in enumerate(nums):\n"
            "        # Check complement\n"
            "        pass\n"
            "    return None\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Classic sorted & unsorted pairs",
                is_sample=True,
                input_repr="[2, 7, 11, 15], target=9",
                expected_output="(0, 1)",
                harness_expr="two_sum([2, 7, 11, 15], 9)",
            ),
            CodingTestCase(
                case_id="tc2",
                label="Duplicate values",
                is_sample=False,
                input_repr="[3, 3], target=6",
                expected_output="(0, 1)",
                harness_expr="two_sum([3, 3], 6)",
            ),
        ),
    ),
    CodingProblem(
        problem_id="dsa-valid-parentheses",
        language="dsa",
        difficulty="medium",
        title="Balanced Brackets Validator",
        topic_tags=("Stack", "Parsing", "Strings"),
        description=(
            "Given a string containing `'()[]{}'`, determine if every opening bracket is closed "
            "by the matching bracket type in proper LIFO order."
        ),
        constraints=("Handle empty string cleanly as True.", "Time O(n), Space O(n)."),
        example_text='Input: "({[]})" -> True | Input: "([)]" -> False',
        starter_code=(
            "def is_balanced(expr: str) -> bool:\n"
            "    stack: list[str] = []\n"
            "    pairs = {')': '(', ']': '[', '}': '{'}\n"
            "    return len(stack) == 0\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Nested & interleaved brackets",
                is_sample=True,
                input_repr='"({[]})"',
                expected_output="True",
                harness_expr='is_balanced("({[]})")',
            ),
            CodingTestCase(
                case_id="tc2",
                label="Mismatched brackets",
                is_sample=False,
                input_repr='"([)]"',
                expected_output="False",
                harness_expr='is_balanced("([)]")',
            ),
        ),
    ),
    CodingProblem(
        problem_id="dsa-shortest-grid-bfs",
        language="dsa",
        difficulty="hard",
        title="Shortest Path in Binary Grid (BFS)",
        topic_tags=("Graphs", "BFS", "Shortest Path"),
        description=(
            "Given an `R x C` grid where `0` is open and `1` is blocked, return the minimum steps "
            "to travel from `(0, 0)` to `(R-1, C-1)` moving 4-directionally, or `-1` if unreachable."
        ),
        constraints=(
            "Handle blocked start or target -> -1.",
            "Use collections.deque for O(R*C) BFS.",
        ),
        example_text="Input: [[0,0,0],[1,1,0],[0,0,0]] -> 4",
        starter_code=(
            "from collections import deque\n\n"
            "def shortest_grid_path(grid: list[list[int]]) -> int:\n"
            "    if not grid or grid[0][0] == 1:\n"
            "        return -1\n"
            "    # Implement 4-way BFS\n"
            "    return -1\n"
        ),
        test_cases=(
            CodingTestCase(
                case_id="tc1",
                label="Open vs blocked obstacle path",
                is_sample=True,
                input_repr="[[0,0,0],[1,1,0],[0,0,0]]",
                expected_output="4",
                harness_expr="shortest_grid_path([[0,0,0],[1,1,0],[0,0,0]])",
            ),
            CodingTestCase(
                case_id="tc2",
                label="Blocked start cell",
                is_sample=False,
                input_repr="[[1,0],[0,0]]",
                expected_output="-1",
                harness_expr="shortest_grid_path([[1,0],[0,0]])",
            ),
        ),
    ),
)


def list_coding_problems(
    *,
    language: str | None = None,
    difficulty: str | None = None,
) -> list[CodingProblem]:
    """Filter coding practice bank cleanly by language track and difficulty."""
    lang_f = str(language or "").strip().lower()
    diff_f = str(difficulty or "").strip().lower()
    return [
        p
        for p in _PROBLEMS
        if (not lang_f or lang_f == "all" or p.language == lang_f)
        and (not diff_f or diff_f == "all" or p.difficulty == diff_f)
    ]


def get_coding_problem(problem_id: str) -> CodingProblem | None:
    """Return problem specification by stable ID."""
    return next((p for p in _PROBLEMS if p.problem_id == problem_id), None)


def _execute_sql_readonly_sandbox(
    problem: CodingProblem,
    query_sql: str,
    *,
    sample_only: bool,
) -> CodingExecutionReport:
    """Run user SQL safely inside an ephemeral read-only in-memory SQLite instance."""
    clean_sql = (query_sql or "").strip()
    cases = [tc for tc in problem.test_cases if (tc.is_sample or not sample_only)]
    if not clean_sql:
        return CodingExecutionReport(
            problem_id=problem.problem_id,
            language="sql",
            action_type="run" if sample_only else "submit",
            execution_status="error",
            syntax_valid=False,
            passed_tests=0,
            total_tests=len(cases),
            summary_message="Enter a SQL SELECT query before running.",
            error_message="SQL query cannot be empty.",
            sandbox_mode="sqlite_memory_readonly",
        )

    # Reject multi-statement chaining upfront
    stripped_no_trailing = clean_sql.rstrip("; \n\r\t")
    if ";" in stripped_no_trailing:
        return CodingExecutionReport(
            problem_id=problem.problem_id,
            language="sql",
            action_type="run" if sample_only else "submit",
            execution_status="error",
            syntax_valid=False,
            passed_tests=0,
            total_tests=len(cases),
            summary_message="Blocked multi-statement SQL input.",
            error_message="Submit exactly one read-only SELECT / WITH query without embedded semicolons.",
            sandbox_mode="sqlite_memory_readonly",
        )

    allowed_actions = {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
    }

    def _readonly_authorizer(action: int, arg1: Any, arg2: Any, db: Any, trig: Any) -> int:
        _ = (arg1, arg2, db, trig)
        return sqlite3.SQLITE_OK if action in allowed_actions else sqlite3.SQLITE_DENY

    case_results: list[CodingCaseResult] = []
    passed = 0
    first_err = ""

    for tc in cases:
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(tc.setup_sql)
            steps = {"count": 0}

            def _progress(counter: dict[str, int] = steps) -> int:
                counter["count"] += 1
                return 1 if counter["count"] > 500 else 0  # caps at 500 * 1000 VM ops

            conn.set_progress_handler(_progress, 1000)
            conn.set_authorizer(_readonly_authorizer)
            cur = conn.execute(stripped_no_trailing)
            actual_rows = tuple(tuple(r) for r in cur.fetchall())
            ok = actual_rows == tc.expected_rows
            if ok:
                passed += 1
            case_results.append(
                CodingCaseResult(
                    case_id=tc.case_id,
                    label=tc.label,
                    passed=ok,
                    status="passed" if ok else "failed",
                    expected=repr(list(tc.expected_rows)),
                    actual=repr(list(actual_rows)),
                    message="Output rows matched expected result." if ok else "Result rows differ.",
                )
            )
        except sqlite3.Error as exc:
            err_msg = str(exc)
            if not first_err:
                first_err = err_msg
            case_results.append(
                CodingCaseResult(
                    case_id=tc.case_id,
                    label=tc.label,
                    passed=False,
                    status="error",
                    expected=repr(list(tc.expected_rows)),
                    actual="",
                    message=err_msg,
                )
            )
        finally:
            conn.close()

    total = len(cases)
    status = "error" if first_err and passed == 0 else ("passed" if passed == total else "failed")
    return CodingExecutionReport(
        problem_id=problem.problem_id,
        language="sql",
        action_type="run" if sample_only else "submit",
        execution_status=status,
        syntax_valid=(not bool(first_err)),
        passed_tests=passed,
        total_tests=total,
        summary_message=(
            f"SQL Sandbox: {passed} / {total} test case(s) passed inside isolated in-memory SQLite."
            if not first_err
            else f"SQL Error: {first_err}"
        ),
        error_message=first_err,
        sandbox_mode="sqlite_memory_readonly",
        case_results=tuple(case_results),
    )


def _check_static_syntax(language: str, code: str) -> tuple[bool, str]:
    """Perform safe AST/structural syntax validation only (never executes untrusted code)."""
    clean = (code or "").strip()
    if not clean:
        return False, "Code editor is empty. Write your solution before running or submitting."

    if language in {"python", "dsa"}:
        try:
            ast.parse(clean)
            return True, ""
        except SyntaxError as exc:
            line = exc.lineno or 1
            return False, f"Python SyntaxError at line {line}: {exc.msg}"

    if language == "java":
        if "class " not in clean:
            return False, "Java SyntaxCheck: Expected a class declaration (e.g. `class Solution`)."
        if clean.count("{") != clean.count("}"):
            return False, "Java SyntaxCheck: Unbalanced curly braces `{` and `}`."
        if clean.count("(") != clean.count(")"):
            return False, "Java SyntaxCheck: Unbalanced parentheses `(` and `)`."
        return True, ""

    return False, f"Unsupported language: {language}"


def evaluate_coding_submission(
    *,
    settings: AppSettings,
    problem: CodingProblem,
    submitted_code: str,
    action_type: str = "run",
    transport: httpx.BaseTransport | None = None,
) -> CodingExecutionReport:
    """Safely evaluate coding submission without ever executing untrusted Python/Java on server."""
    sample_only = str(action_type).strip().lower() != "submit"
    act_clean = "run" if sample_only else "submit"

    if problem.language == "sql":
        return _execute_sql_readonly_sandbox(problem, submitted_code, sample_only=sample_only)

    syntax_ok, syntax_err = _check_static_syntax(problem.language, submitted_code)
    cases = [tc for tc in problem.test_cases if (tc.is_sample or not sample_only)]

    if not syntax_ok:
        return CodingExecutionReport(
            problem_id=problem.problem_id,
            language=problem.language,
            action_type=act_clean,
            execution_status="error",
            syntax_valid=False,
            passed_tests=0,
            total_tests=len(cases),
            summary_message="Syntax error detected during safe static check.",
            error_message=syntax_err,
            sandbox_mode="unavailable_static_only",
        )

    if not settings.has_code_sandbox:
        return CodingExecutionReport(
            problem_id=problem.problem_id,
            language=problem.language,
            action_type=act_clean,
            execution_status="unavailable",
            syntax_valid=True,
            passed_tests=0,
            total_tests=len(cases),
            summary_message=(
                "Syntax check passed cleanly. Remote code execution sandbox service is not "
                "configured on this server (untrusted Python/Java code is never executed directly "
                "on the app server, and results are never faked)."
            ),
            error_message=(
                "Execution Sandbox Unavailable: Configure `CODE_SANDBOX_URL` (Piston-compatible "
                "sandbox endpoint) in `.env` to run live Python/Java/DSA test cases."
            ),
            sandbox_mode="unavailable_static_only",
            case_results=tuple(
                CodingCaseResult(
                    case_id=tc.case_id,
                    label=tc.label,
                    passed=False,
                    status="unavailable",
                    expected=tc.expected_output,
                    actual="Not executed (no remote sandbox configured)",
                    message="Requires configured remote sandbox for runtime test execution.",
                )
                for tc in cases
            ),
        )

    # Configured external remote sandbox execution via httpx (never local exec/subprocess)
    sandbox_url = str(settings.code_sandbox_url or "").strip()
    runtime_lang = "java" if problem.language == "java" else "python"
    filename = "Main.java" if runtime_lang == "java" else "solution.py"
    wrapped_code, uses_markers = _build_wrapped_program(
        problem=problem, submitted_code=submitted_code, cases=cases
    )

    try:
        with httpx.Client(
            timeout=settings.http_timeout_seconds,
            transport=transport,
            trust_env=False,
        ) as client:
            is_judge0 = "judge0" in sandbox_url.lower() or sandbox_url.rstrip("/").endswith(
                "/submissions"
            )
            if is_judge0:
                sep = "&" if "?" in sandbox_url else "?"
                exec_url = (
                    sandbox_url
                    if "wait=true" in sandbox_url.lower()
                    else f"{sandbox_url}{sep}wait=true"
                )
                lang_id = 91 if runtime_lang == "java" else 100
                resp = client.post(
                    exec_url,
                    json={"language_id": lang_id, "source_code": wrapped_code},
                )
                resp.raise_for_status()
                data = resp.json()
                compile_err = str(data.get("compile_output") or "").strip()
                stderr = str(data.get("stderr") or "").strip()
                stdout = str(data.get("stdout") or "").strip()
                status_obj = data.get("status") or {}
                status_id = int(status_obj.get("id") or 3)
                status_desc = str(status_obj.get("description") or "")
                if compile_err or (status_id not in {3, 4} and (stderr or status_desc)):
                    err_txt = compile_err or stderr or f"Sandbox status: {status_desc}"
                    return CodingExecutionReport(
                        problem_id=problem.problem_id,
                        language=problem.language,
                        action_type=act_clean,
                        execution_status="error",
                        syntax_valid=True,
                        passed_tests=0,
                        total_tests=len(cases),
                        summary_message="Remote Judge0 execution reported a compile or runtime error.",
                        error_message=err_txt[:1000],
                        sandbox_mode="remote_sandbox",
                    )
            else:
                resp = client.post(
                    sandbox_url,
                    json={
                        "language": runtime_lang,
                        "version": "*",
                        "files": [{"name": filename, "content": wrapped_code}],
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                run_info = data.get("run") or {}
                stderr = str(run_info.get("stderr") or "").strip()
                stdout = str(run_info.get("stdout") or "").strip()
                exit_code = int(run_info.get("code") or 0)
                if exit_code != 0 or stderr:
                    return CodingExecutionReport(
                        problem_id=problem.problem_id,
                        language=problem.language,
                        action_type=act_clean,
                        execution_status="error",
                        syntax_valid=True,
                        passed_tests=0,
                        total_tests=len(cases),
                        summary_message="Remote sandbox execution returned an error.",
                        error_message=stderr or f"Process exited with code {exit_code}",
                        sandbox_mode="remote_sandbox",
                    )

            matched_cases: list[CodingCaseResult] = []
            passed = 0
            if uses_markers:
                parsed_out, parsed_err = _parse_harness_stdout(stdout)
                for tc in cases:
                    if tc.case_id in parsed_err:
                        matched_cases.append(
                            CodingCaseResult(
                                case_id=tc.case_id,
                                label=tc.label,
                                passed=False,
                                status="error",
                                expected=tc.expected_output,
                                actual="",
                                message=parsed_err[tc.case_id],
                            )
                        )
                        continue
                    actual_val = parsed_out.get(tc.case_id, "(no output produced)")
                    ok = tc.case_id in parsed_out and actual_val == tc.expected_output
                    if ok:
                        passed += 1
                    matched_cases.append(
                        CodingCaseResult(
                            case_id=tc.case_id,
                            label=tc.label,
                            passed=ok,
                            status="passed" if ok else "failed",
                            expected=tc.expected_output,
                            actual=actual_val[:400],
                            message="Matched expected output." if ok else "Output did not match.",
                        )
                    )
            else:
                for tc in cases:
                    ok = bool(tc.expected_output and tc.expected_output in stdout)
                    if ok:
                        passed += 1
                    matched_cases.append(
                        CodingCaseResult(
                            case_id=tc.case_id,
                            label=tc.label,
                            passed=ok,
                            status="passed" if ok else "failed",
                            expected=tc.expected_output,
                            actual=stdout[:400] or "(empty stdout)",
                            message="Matched expected output." if ok else "Output did not match.",
                        )
                    )

            return CodingExecutionReport(
                problem_id=problem.problem_id,
                language=problem.language,
                action_type=act_clean,
                execution_status="passed" if passed == len(cases) else "failed",
                syntax_valid=True,
                passed_tests=passed,
                total_tests=len(cases),
                summary_message=f"Remote Sandbox: {passed} / {len(cases)} test check(s) passed.",
                sandbox_mode="remote_sandbox",
                case_results=tuple(matched_cases),
            )
    except Exception as exc:
        return CodingExecutionReport(
            problem_id=problem.problem_id,
            language=problem.language,
            action_type=act_clean,
            execution_status="unavailable",
            syntax_valid=True,
            passed_tests=0,
            total_tests=len(cases),
            summary_message="Remote code sandbox request failed safely.",
            error_message=f"Remote sandbox unavailable: {type(exc).__name__}",
            sandbox_mode="unavailable_static_only",
        )


def _build_wrapped_program(
    *,
    problem: CodingProblem,
    submitted_code: str,
    cases: list[CodingTestCase],
) -> tuple[str, bool]:
    """Attach isolated deterministic test driver when harness expressions are defined."""
    if not cases or not all(tc.harness_expr for tc in cases):
        return submitted_code, False

    if problem.language in {"python", "dsa"}:
        lines = [
            submitted_code.rstrip(),
            "",
            "import json as _cl_json",
            "def _cl_eval_case(_cid, _fn):",
            "    try:",
            '        print(f"__CL_OUT__{_cid}__" + _cl_json.dumps(repr(_fn())))',
            "    except Exception as _exc:",
            '        print(f"__CL_ERR__{_cid}__" + _cl_json.dumps(f"{type(_exc).__name__}: {_exc}"))',
        ]
        for tc in cases:
            lines.append(f"_cl_eval_case({tc.case_id!r}, lambda: ({tc.harness_expr}))")
        return "\n".join(lines) + "\n", True

    if problem.language == "java":
        clean_java = re.sub(r"\bpublic\s+class\s+Solution\b", "class Solution", submitted_code)
        body = [
            clean_java.rstrip(),
            "",
            "public class Main {",
            "    public static void main(String[] args) {",
        ]
        for tc in cases:
            body.append("        try {")
            body.append(
                f'            System.out.println("__CL_OUT__{tc.case_id}__" + ({tc.harness_expr}));'
            )
            body.append("        } catch (Throwable _e) {")
            body.append(
                f'            System.out.println("__CL_ERR__{tc.case_id}__" + _e.toString());'
            )
            body.append("        }")
        body.extend(["    }", "}"])
        return "\n".join(body) + "\n", True

    return submitted_code, False


def _parse_harness_stdout(stdout: str) -> tuple[dict[str, str], dict[str, str]]:
    """Parse per-test-case markers emitted by deterministic sandbox harnesses."""
    out_map: dict[str, str] = {}
    err_map: dict[str, str] = {}
    for line in (stdout or "").splitlines():
        if line.startswith("__CL_OUT__"):
            rest = line[len("__CL_OUT__") :]
            cid, sep, payload = rest.partition("__")
            if sep:
                if payload.startswith('"'):
                    try:
                        out_map[cid] = str(json.loads(payload))
                        continue
                    except (json.JSONDecodeError, ValueError, TypeError) as exc:
                        _LOGGER.debug("Falling back to raw stdout token for %s: %s", cid, exc)
                out_map[cid] = payload.strip()
        elif line.startswith("__CL_ERR__"):
            rest = line[len("__CL_ERR__") :]
            cid, sep, payload = rest.partition("__")
            if sep:
                if payload.startswith('"'):
                    try:
                        err_map[cid] = str(json.loads(payload))
                        continue
                    except (json.JSONDecodeError, ValueError, TypeError) as exc:
                        _LOGGER.debug("Falling back to raw stderr token for %s: %s", cid, exc)
                err_map[cid] = payload.strip()
    return out_map, err_map
