import com.intellij.openapi.util.Disposer;
import com.intellij.psi.PsiElement;
import com.intellij.psi.PsiErrorElement;
import com.intellij.psi.util.PsiTreeUtil;
import org.jetbrains.kotlin.cli.jvm.compiler.EnvironmentConfigFiles;
import org.jetbrains.kotlin.cli.jvm.compiler.KotlinCoreEnvironment;
import org.jetbrains.kotlin.config.CompilerConfiguration;
import org.jetbrains.kotlin.config.KotlinCompilerVersion;
import org.jetbrains.kotlin.psi.*;
import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.util.Base64;

public final class EGPsiIndex {
  static String enc(String s) { return Base64.getEncoder().encodeToString(s.getBytes(StandardCharsets.UTF_8)); }
  static String kind(PsiElement e) {
    if(e instanceof KtClass c) return c.isInterface()?"interface":c.isAnnotation()?"annotation_class":"class";
    if(e instanceof KtObjectDeclaration) return "object";
    if(e instanceof KtNamedFunction f) return f.getReceiverTypeReference()!=null?"extension_function":f.getParent() instanceof KtClassBody?"method":"function";
    if(e instanceof KtProperty) return "property";
    if(e instanceof KtConstructor) return "constructor";
    if(e instanceof KtTypeAlias) return "type_alias";
    if(e instanceof KtAnnotationEntry) return "annotation";
    return null;
  }
  public static void main(String[] args) throws Exception {
    if(args.length!=1) throw new IllegalArgumentException("one source");
    Path p=Path.of(args[0]); if(Files.size(p)>2097152) throw new IllegalArgumentException("source budget");
    var d=Disposer.newDisposable();
    try {
      var env=KotlinCoreEnvironment.createForProduction(d,new CompilerConfiguration(),EnvironmentConfigFiles.JVM_CONFIG_FILES);
      var f=new KtPsiFactory(env.getProject(),false).createFile(p.getFileName().toString(),Files.readString(p));
      var errors=PsiTreeUtil.collectElementsOfType(f,PsiErrorElement.class);
      System.out.println("VERSION\t"+KotlinCompilerVersion.VERSION+"\t"+errors.size());
      for(var e:errors.stream().limit(32).toList()) System.out.println("ERROR\t"+e.getTextOffset());
      if(!errors.isEmpty()) return;
      System.out.println("IMPORT\t"+enc("package "+f.getPackageFqName().asString()));
      for(var i:f.getImportDirectives()) System.out.println("IMPORT\t"+enc(i.getText()));
      int n=0;
      for(var e:PsiTreeUtil.collectElementsOfType(f,PsiElement.class)) {
        String k=kind(e);if(k==null) continue;
        if(++n>20000) throw new IllegalArgumentException("symbol budget");
        String name=e instanceof KtNamedDeclaration a?a.getName():null;
        if(e instanceof KtConstructor) name="<init>";
        if(e instanceof KtAnnotationEntry a) name=a.getShortName()==null?null:a.getShortName().asString();
        if(name==null) name="<anonymous>";
        var r=e.getTextRange();PsiElement parent=e.getParent();
        while(parent!=null && kind(parent)==null) parent=parent.getParent();
        int pa=parent==null?-1:parent.getTextRange().getStartOffset();
        int pb=parent==null?-1:parent.getTextRange().getEndOffset();
        System.out.println("DEF\t"+k+"\t"+enc(name)+"\t"+r.getStartOffset()+"\t"+r.getEndOffset()+"\t"+pa+"\t"+pb);
      }
    } finally {Disposer.dispose(d);}
  }
}
