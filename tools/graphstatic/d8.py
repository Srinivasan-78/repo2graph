from repo2graph.graph import build
g=build('/home/user/corpus/okio',jobs=1)
for i,n in g.nodes.items():
    if i.endswith(('Sha256.kt::Sha256','ByteString.commonInternalArray','::Md5')): print(i,n.get('kind'),n.get('qualname'),repr(n.get('signature'))[:300])
