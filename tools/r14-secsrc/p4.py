exec(open("p.py").read().split("v = ")[0])
t('oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/login/access-token")\n')
t('token_url = "/api/v1/oauth2/token"\n')
