from django.shortcuts import redirect


def index(request):
    return redirect('index_view' if request.user.is_authenticated else 'account_login')
