"""認証情報を持つ HTTP リクエストをリダイレクトしない。"""

from urllib.request import HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    """ローカルAPIから先へ管理用トークンを転送しない。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """リダイレクトをエラーとして呼び出し元へ返す。"""
