"""Review round 12: secrets passed by position, and SDK SecureString forms."""

from __future__ import annotations

import time

import pytest

from repo2graph.security import redact_content

# Built at runtime: no token literal in the file.
PW = "hun" + "ter2abc"
SYM = "P@ss" + "w0rd!24"
KEY = "Zq7" + "mKp2Lw9xVt4R"

LEAKS = [
    # R12S-1: UI tests typing into a password field
    "await page.fill('#password', '@');",
    "await page.type('#password','@')",
    "await page.fill('[data-testid=password]','@')",
    "$('#password').setValue('@')",
    "await page.locator('input[type=password]').fill('@')",
    'cy.get("#password").type("@")',
    'cy.get("input[name=password]").type("@{enter}")',
    "cy.get('#password').clear().type('@', { log: false })",
    "await page.getByRole('textbox', { name: 'Password' }).fill('@');",
    'driver.findElement(By.id("password")).sendKeys("@");',
    'driver.find_element(By.ID, "password").send_keys("@")',
    'page.locator("#password").fill("@")',
    "fill_in 'Password', with: '@'",
    'fill_in("user_password", with: "@")',
    # R12S-2: hash and verify calls
    'const hashed = await bcrypt.hash("@", 10);',
    "bcrypt.hashSync('@', salt)",
    'bcrypt.hashpw(b"@", bcrypt.gensalt())',
    'BCrypt.hashpw("@", BCrypt.gensalt())',
    'await bcrypt.compare("@", user.hash)',
    'bcrypt.checkpw("@".encode(), stored)',
    'bcrypt.CompareHashAndPassword(hash, []byte("@"))',
    "password_hash('@', PASSWORD_BCRYPT)",
    "password_verify('@', $row['hash'])",
    'await argon2.hash("@")',
    'await argon2.verify(stored, "@")',
    'argon2.IDKey([]byte("@"), salt, 1, 64*1024, 4, 32)',
    "crypto.scryptSync('@', salt, 64)",
    'hashlib.scrypt(b"@", salt=salt, n=2, r=8, p=1)',
    'scrypt.Key([]byte("@"), salt, 32768, 8, 1, 32)',
    "crypto.pbkdf2Sync('@', salt, 1000, 64, 'sha512')",
    'pbkdf2.Key([]byte("@"), salt, 4096, 32, sha1.New)',
    'hashlib.pbkdf2_hmac("sha256", b"@", salt, 100000)',
    "hash_pbkdf2('sha256', '@', $salt, 1000)",
    'make_password("@")',
    'user.check_password("@")',
    'user.set_password("@")',
    'generate_password_hash("@")',
    'check_password_hash(stored, "@")',
    'pwd_context.hash("@")',
    'passwordEncoder.encode("@")',
    # R12S-3: account creation
    'User.objects.create_user("alice", "alice@example.com", "@")',
    "User.objects.create_superuser('admin', '', '@')",
    'createUserWithEmailAndPassword(auth, "a@example.com", "@")',
    'firebase.auth().signInWithEmailAndPassword("a@example.com", "@")',
    'authenticate("alice", "@")',
    # R12S-4: HMAC keys and binds
    'mac := hmac.New(sha256.New, []byte("@"))',
    "return hash_hmac('sha256', $payload, '@');",
    'OpenSSL::HMAC.hexdigest("SHA256", "@", data)',
    'OpenSSL::HMAC.digest(digest, "@", data)',
    'hmac.digest(b"@", msg, "sha256")',
    'new HMACSHA256(Encoding.UTF8.GetBytes("@"))',
    'Hmac::<Sha256>::new_from_slice(b"@")',
    'ldap.simple_bind_s("cn=admin", "@")',
    'ldap_bind($conn, "cn=admin", "@");',
    # R12S-5: SSM SecureString
    'new PutParameterRequest { Name = "/a", Value = "@", Type = ParameterType.SecureString }',
    'new PutParameterRequest { Type = ParameterType.SecureString, Value = "@" }',
    'ssm.put_parameter(name: "/a", value: "@", type: "SecureString")',
    'ssm.put_parameter(type: :SecureString, name: "/a", value: "@")',
]


@pytest.mark.parametrize("value", [PW, SYM, KEY])
@pytest.mark.parametrize("line", LEAKS)
def test_positional_secret_is_redacted(line: str, value: str) -> None:
    out, _ = redact_content(
        line.replace("@example", "\0").replace("@", value).replace("\0", "@example")
    )
    assert value not in out
    assert "[REDACTED" in out


ORDINARY = [
    "page.fill('#email', 'a1@example.com')",
    "page.fill('#password-hint-email', 'Alice1x')",
    "cy.get('#name').type('Alice1')",
    "cy.get('#password').type('{selectall}')",
    "page.fill('#password', process.env.E2E_PASSWORD)",
    "page.fill('#password', `${user.pw}`)",
    "await page.locator('#password').press('Control+A1')",
    "expect(field('password')).toBeVisible(); name.fill('Alice1')",
    'hashlib.sha256(b"abc123def")',
    'bcrypt.hash(password, "saltValue1")',
    "bcrypt.hash(req.body.password, 10)",
    'argon2.verify("storedHash1", password)',
    'hmac.New(sha256.New, []byte(os.Getenv("KEY_V2")))',
    "hash_hmac('sha256', 'payload-v1.x', $key)",
    'OpenSSL::HMAC.hexdigest("SHA256", key, "body Data1")',
    'create_user("alice", "a1@example.com")',
    'create_user("team", "Alice Smith", "Member2")',
    'authenticate("jwt", options)',
    'authenticate(request, username="alice")',
    'pbkdf2_hmac("sha256", password, salt, 100000)',
    'ssm.put_parameter(name: "/a", value: "Plain-Value1", type: "String")',
    "fill_in 'Email', with: 'Alice1x'",
    'set_password("changeme123!")',
    'user.check_password("your-Password1")',
]


@pytest.mark.parametrize("line", ORDINARY)
def test_ordinary_code_is_unchanged(line: str) -> None:
    assert redact_content(line) == (line, 0)


def _cpu(text: str) -> float:
    start = time.process_time()
    redact_content(text)
    return time.process_time() - start


@pytest.mark.parametrize(
    "unit",
    [
        "bcrypt.hash(",
        "bcrypt.hash('x',",
        'page.fill("password", ',
        "password').type(",
        "('password' ",
        "fill_in 'password' ",
        "hmac.New(a, []byte(",
        "create_user(a,\n",
        "put_parameter(a: 1, ",
        "authenticate ('",
    ],
)
def test_positional_scan_is_linear(unit: str) -> None:
    # Scaling, not seconds: CI runners are several times slower than a desktop.
    small, large = _cpu(unit * 500), _cpu(unit * 2000)
    assert large < 1 or large < 10 * small  # 4x the input: linear is 4x, quadratic 16x
