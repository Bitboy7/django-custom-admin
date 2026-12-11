from django.contrib.auth.decorators import login_required
from django.shortcuts import render

def index(request):
    return render(request, 'index.html')

def data(request):
    return render(request, 'data.html')

@login_required
def catalogo_list(request):
    return render(request, 'catalogo.html')


