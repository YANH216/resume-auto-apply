# -*- coding: utf-8 -*-
"""平台配置（登录页、首页、登录检测提示）。"""

PLATFORMS = {
    "liepin": {
        "name": "猎聘",
        "home_url": "https://www.liepin.com/",
        "check_url": "https://www.liepin.com/",
        "login_url_hints": ("login", "passport"),
        "logged_in_url_hints": ("c.liepin.com",),
    },
    "boss": {
        "name": "BOSS直聘",
        "home_url": "https://www.zhipin.com/",
        "login_url": "https://www.zhipin.com/web/user/?ka=header-login",
        "check_url": "https://www.zhipin.com/web/geek/recommend",
        "login_url_hints": ("/web/user", "login"),
        "logged_in_url_hints": ("/web/geek", "/web/chat"),
    },
    "zhaopin": {
        "name": "智联招聘",
        "home_url": "https://www.zhaopin.com/",
        "login_url": "https://passport.zhaopin.com/login",
        "check_url": "https://i.zhaopin.com/",
        "login_url_hints": ("passport", "login"),
        "logged_in_url_hints": ("i.zhaopin.com",),
    },
    "job51": {
        "name": "前程无忧",
        "home_url": "https://www.51job.com/",
        "login_url": "https://login.51job.com/",
        "check_url": "https://www.51job.com/",
        "login_url_hints": ("login", "passport"),
        "logged_in_url_hints": (),
    },
}
