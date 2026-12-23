"""A small same-origin login page for invited trial users."""

from html import escape


def login_page(error=""):
    return """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>试用登录 · 研究生办事助手</title>
<style>body{margin:0;background:#f8f7f4;color:#292929;font:16px/1.7 system-ui,sans-serif}
main{max-width:380px;margin:12vh auto;padding:32px;background:white;border:1px solid #ded7d0}
h1{font-size:24px;color:#93000b}label,input,button{display:block;width:100%;box-sizing:border-box}
input{padding:12px;margin:8px 0 20px;border:1px solid #c7bdb7;font:inherit}
button{background:#93000b;color:white;border:0;padding:12px;font:inherit;cursor:pointer}
.error{color:#ae1420}small{color:#666}@media(max-width:480px){main{margin:40px 16px;padding:24px}}</style></head>
<body><main><small>山西财经大学统计学院 · 课程实践原型</small><h1>研究生办事助手</h1>
<p>请输入邀请人提供的试用口令。</p>""" + (f'<p class="error" role="alert">{escape(error)}</p>' if error else "") + """
<form method="post" action="/trial/login"><label for="password">试用口令</label>
<input type="password" id="password" name="password" autocomplete="current-password" required maxlength="128">
<button type="submit">进入试用</button></form></main></body></html>"""
